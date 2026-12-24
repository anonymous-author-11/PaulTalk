from hi import *
from mid import *
from utils import *
from export_surface import AliasDecl, ResolvedAliasExport
from itertools import product, chain, combinations
from xdsl.ir import Block, Region, Operation, SSAValue
from xdsl.dialects import arith, cf
import random
import graph_utils as nx
from dataclasses import dataclass, field, replace
from pathlib import Path
from warnings import warn_explicit
from qualified_names import logical_module_path
from constraint_graph_rx import *
from region_frames import RegionResult, RegionShape, RegionSignature, generic_projections, input_paths, region_counts
from region_codegen import RegionEmitter, RegionInputs
from type_bounds import Bound
from region_views import Condition, View, decode_guards, encode_guards, reachability, value_cases
from region_frames import region_member
from self_codegen import describe_self

def type_subterm(candidate, typ):
    if isinstance(typ, FatPtr): children = typ.type_params.data if isinstance(typ.type_params, ArrayAttr) else ()
    elif isinstance(typ, Union): children = typ.types.data
    else: return False
    return any(candidate == child or type_subterm(candidate, child) for child in children)

@dataclass
class TypeCache:
    subtype: dict
    matches: dict
    simplify: dict
    ancestors: dict
    returns: dict
    shapes: dict
    constraints: dict

    @classmethod
    def empty(cls):
        return TypeCache({}, {}, {}, {}, {}, {}, {})

class TypeEnvironment:
    aliases: dict
    declared_aliases: dict
    comp_unit: "CompilationUnit"
    cache_key: frozenset
    classes: dict
    functions: dict
    caches: dict

    def __init__(self, parent=None):
        self.aliases = parent.aliases.copy() if parent else {}
        self.bounds = parent.bounds.copy() if parent else {}
        self.declared_aliases = parent.declared_aliases if parent else {}
        self.comp_unit = parent.comp_unit if parent else None
        self.cache_key = parent.cache_key if parent else frozenset()
        self.classes = parent.classes if parent else {}
        self.functions = parent.functions if parent else {}
        self.caches = parent.caches if parent else {}
        self.active_subtypes = set()

    def add_alias(self, key, value):
        if key == value: return
        previous = self.aliases.get(key)
        if previous == value: return
        self.aliases[key] = value
        self.replace_key((key, previous) if previous is not None else None, (key, value))

    def remove_alias(self, key):
        previous = self.aliases.pop(key)
        self.replace_key((key, previous), None)

    def replace_key(self, previous, current):
        # Set operations reuse the stored hashes of unchanged entries.
        if previous is not None: self.cache_key = self.cache_key.difference((previous,))
        if current is not None: self.cache_key = self.cache_key.union((current,))

    def refresh_key(self):
        self.cache_key = frozenset(self.aliases.items()) | frozenset(Bound(param, upper) for param, upper in self.bounds.items())

    def bound(self, typ):
        if isinstance(typ, SelfType): return typ.upper()
        seen = set()
        while isinstance(typ, TypeParameter):
            if typ in seen: return Any()
            seen.add(typ)
            typ = self.simplify(self.bounds.get(typ, Any()))
        return typ

    def value_type_possible(self, typ, resolving=frozenset()):
        typ = self.simplify(typ)
        if typ in resolving: return True
        if isinstance(typ, TypeParameter): return self.value_type_possible(self.bound(typ), resolving | {typ})
        if typ == Any() or is_value_type(typ): return True
        if isinstance(typ, Tuple): return all(self.value_type_possible(part, resolving) for part in typ.types)
        if isinstance(typ, Union): return any(self.value_type_possible(part, resolving) for part in typ.types)
        if isinstance(typ, Intersection): return all(self.value_type_possible(part, resolving) for part in typ.types)
        if not isinstance(typ, FatPtr): return False
        values = [value for value in builtin_types.values() if is_value_type(value)]
        if not get_nested_type_parameters(typ): return any(self.subtype(value, typ) for value in values)
        parents = (parent for value in values for parent in self.ancestors(value) if isinstance(parent, FatPtr))
        return any(parent.cls == typ.cls and parent.path == typ.path for parent in parents)

    def method_bound(self, typ, name):
        bound = self.bound(typ)
        if not isinstance(bound, Intersection): return bound
        candidates = [part for part in bound.types if isinstance(part, FatPtr) or self.primitive_class(part)]
        candidates = [part for part in candidates if any(m.name == name for m in self.get_class(None, part).all_method_definitions())]
        if len(candidates) != 1:
            raise Exception(f"Method {name} is not uniquely provided by the bounds of {typ}")
        return candidates[0]

    def assume_bounds(self, clauses, info, parameters):
        for clause in clauses:
            valid = clause.parameter.cls.data in {param.label.data for param in parameters}
            if not valid: raise Exception(f"{info}: Bound must constrain a declared type parameter: {clause.parameter}")
            param = self.simplify(clause.parameter)
            if not isinstance(param, TypeParameter): continue
            upper = self.simplify(clause.upper)
            self.assume_bound(param, upper)

    def assume_bound(self, param, upper):
        if upper == param: return
        previous = self.bounds.get(param)
        if previous == upper: return
        if previous is not None and previous != Any(): upper = Intersection.from_list([previous, upper])
        self.bounds[param] = upper
        old_bound = Bound(param, previous) if previous is not None else None
        self.replace_key(old_bound, Bound(param, upper))

    def bounds_hold(self, clauses, formal, concrete):
        for clause in clauses:
            parameter = self.specialize(formal, concrete, clause.parameter)
            upper = self.specialize(formal, concrete, clause.upper)
            # A forwarding clause can specialize a bound to a concrete or
            # compound type. Inside that method the dispatch guard has held.
            assumed = self.bounds.get(parameter)
            if assumed is not None and not isinstance(parameter, TypeParameter) and self.subtype(assumed, upper): continue
            if not self.subtype(parameter, upper): return False
            if not self.class_bound_complete(parameter, upper): return False
        return True

    def class_bound_complete(self, parameter, upper):
        if isinstance(parameter, TypeParameter): return True
        bounds = upper.types if isinstance(upper, Intersection) else (upper,)
        requirements = [self.get_class(None, typ).abstract_class_methods() for typ in bounds if isinstance(typ, FatPtr)]
        required = set().union(*requirements)
        if not required: return True
        if not isinstance(parameter, FatPtr) and self.primitive_class(parameter) is None: return False
        return not required.intersection(self.get_class(None, parameter).abstract_class_methods())

    def add_declared_alias(self, name, path, meaning):
        path = logical_module_path(path)
        if name not in self.declared_aliases:
            self.declared_aliases[name] = {}
        if path in self.declared_aliases[name]:
            raise Exception(f"File {path.name}: Alias {name} already declared in this scope")
        self.declared_aliases[name][path] = meaning

    def add_class(self, cls):
        path = logical_module_path(cls.info.filepath)
        if cls.name in self.classes and path in self.classes[cls.name]:
            raise Exception(f"{cls.info}: Class {cls.name} already declared in this scope")
        if cls.name not in self.classes: self.classes[cls.name] = {}
        self.classes[cls.name][path] = cls

    def add_function(self, fn, name=None):
        name = name or fn.name
        path = logical_module_path(fn.info.filepath)
        if path in self.functions.get(name, ()):
            raise Exception(f"{fn.info}: Function {name} already declared in this scope")
        self.functions.setdefault(name, {})[path] = fn

    def get_declared_alias_definition(self, node_info, alias_name):
        if alias_name not in self.declared_aliases:
            raise Exception(f"{node_info}: Alias {alias_name} has not been declared.")
        aliases = self.declared_aliases[alias_name]
        path = logical_module_path(node_info.filepath) if node_info else None
        if path and path in aliases:
            meaning = aliases[path]
            return path, meaning.resolve(node_info) if isinstance(meaning, AliasDecl) else meaning
        files = [*aliases.keys()]
        if len(files) != 1:
            raise Exception(f"{node_info}: Alias {alias_name} has multiple declarations, in {[file.name for file in files]}.")
        path = files[0]
        meaning = aliases[path]
        return path, meaning.resolve(node_info) if isinstance(meaning, AliasDecl) else meaning

    # This is very ugly hacky code
    def qualify(self, typ, node_info):
        typ = self.simplify(typ)
        if not isinstance(typ, FatPtr):
            return typ
        if typ.path != NoneAttr():
            return typ
        if typ.cls.data not in self.classes:
            raise Exception(f"{node_info}: Class {typ.cls.data} has not been declared.")
        classes = self.classes[typ.cls.data]
        path = logical_module_path(node_info.filepath) if node_info else None
        if (not path) or (path not in classes):
            return typ
        return FatPtr.with_path(typ, path, classes[path].module_id)

    def primitive_class(self, typ):
        if not isinstance(typ, (Integer, Float, Bool)): return None
        classes = self.classes.get(primitive_name(typ), {})
        if len(classes) > 1: raise Exception(f"Primitive {typ} has multiple declarations.")
        return next(iter(classes.values()), None)

    def get_class(self, node_info, typ):
        cls = self.resolve_class(node_info, typ)
        if self.comp_unit: self.comp_unit.require(node_info, cls.info.filepath)
        return cls

    def resolve_class(self, node_info, typ):
        primitive = self.primitive_class(typ)
        if primitive is not None: return primitive
        if not isinstance(typ, FatPtr):
            typ = self.simplify(typ)
        if not isinstance(typ, FatPtr):
            raise Exception(f"{node_info}: Tried to get class of non-fatptr type {typ}")
        if typ.path != NoneAttr():
            return self.get_class_at_path(node_info, typ.cls.data, Path(typ.path.data))
        if typ.cls.data not in self.classes:
            raise Exception(f"{node_info}: Class {typ.cls.data} has not been declared.")
        classes = self.classes[typ.cls.data]
        path = logical_module_path(node_info.filepath) if node_info else None
        if path and path in classes:
            cls = classes[path]
            cls.ensure_type_conformant(node_info)
            return cls
        files = [*classes.keys()]
        if len(files) != 1:
            raise Exception(f"{node_info}: Class {typ.cls.data} has multiple declarations, in {[file.name for file in files]}.")
        cls = next(iter(classes.values()))
        cls.ensure_type_conformant(node_info)
        return cls

    def get_class_at_path(self, node_info, class_name, path):
        path = logical_module_path(path)
        if class_name in self.classes and path in self.classes[class_name]:
            cls = self.classes[class_name][path]
            cls.ensure_type_conformant(node_info)
            return cls
        _, scope = self.comp_unit.repository.load_program_context(self.comp_unit, path)
        type_env = scope.type_env
        if class_name not in type_env.classes or path not in type_env.classes[class_name]:
            raise Exception(f"{node_info}: There is no class {class_name} declared in file {path}.")
        cls = type_env.classes[class_name][path]
        cls.ensure_type_conformant(node_info)
        return cls

    def get_function(self, node_info, fn_name, path=None):
        function = self.resolve_function(node_info, fn_name, path)
        if self.comp_unit: self.comp_unit.require(node_info, function.info.filepath)
        return function

    def resolve_function(self, node_info, fn_name, path):
        if path:
            return self.get_function_at_path(node_info, fn_name, path)
        if fn_name not in self.functions:
            raise Exception(f"{node_info}: Function {fn_name} has not been declared.")
        functions = self.functions[fn_name]
        path = logical_module_path(node_info.filepath) if node_info else None
        if path and path in functions:
            function = functions[path]
            function.ensure_conformant(self.comp_unit, node_info)
            return function
        files = [*functions.keys()]
        if len(files) != 1:
            raise Exception(f"{node_info}: Function {fn_name} has multiple declarations, in {[file.name for file in files]}.")
        function = next(iter(functions.values()))
        function.ensure_conformant(self.comp_unit, node_info)
        return function

    def get_function_at_path(self, node_info, fn_name, path):
        path = logical_module_path(path)
        if fn_name in self.functions and path in self.functions[fn_name]:
            function = self.functions[fn_name][path]
            function.ensure_conformant(self.comp_unit, node_info)
            return function
        _, scope = self.comp_unit.repository.load_program_context(self.comp_unit, path)
        type_env = scope.type_env
        if fn_name not in type_env.functions or path not in type_env.functions[fn_name]:
            raise Exception(f"{node_info}: Function {fn_name} is not declared in file {path}.")
        function = type_env.functions[fn_name][path]
        function.ensure_conformant(self.comp_unit, node_info)
        return function

    def visible_fatptr(self, node_info, name, type_params=None):
        cls = self.get_class(node_info, FatPtr.basic(name))
        typ = FatPtr.basic(name) if not type_params else FatPtr.generic(name, type_params)
        return FatPtr.with_path(typ, logical_module_path(cls.info.filepath), cls.module_id)

    def alias_meaning(self, node_info, meaning):
        if isinstance(meaning, QualifiedType):
            meaning = self.validated_type(node_info, meaning) if meaning.type_params != NoneAttr() else self.simplify_qualified_type(node_info, meaning)
        elif isinstance(meaning, FatPtr) and meaning.type_params != NoneAttr():
            return self.validated_type(node_info, meaning)
        else:
            meaning = self.simplify(meaning)
        if not isinstance(meaning, FatPtr) or meaning.type_params != NoneAttr():
            return meaning
        meaning = self.get_class(node_info, meaning).type()
        if meaning.type_params == NoneAttr():
            return meaning
        return ClassType([meaning.cls, NoneAttr(), meaning.path, meaning.module])

    def instantiate_alias(self, node_info, alias_name, meaning, type_params):
        meaning = self.simplify(meaning)
        if type_params == NoneAttr():
            return meaning
        if not isinstance(meaning, FatPtr) or meaning.type_params != NoneAttr():
            raise Exception(f"{node_info}: Alias {alias_name} does not take type parameters.")
        return self.simplify(ClassType([meaning.cls, type_params, meaning.path, meaning.module]))

    def constructor_context(self, node_info, typ, expected):
        typ = self.simplify(typ)
        if isinstance(typ, SelfType): return typ
        if not isinstance(typ, FatPtr) or typ.type_params != NoneAttr(): return typ
        expected = self.simplify(expected)
        choices = expected.types.data if isinstance(expected, Union) else (expected,)
        if typ.cls.data == "Buffer":
            matches = [choice for choice in choices if isinstance(choice, Buffer)]
        else:
            formal = self.get_class(node_info, typ).type()
            parameters = set(get_nested_type_parameters(formal))
            parents = [parent for parent in self.ancestors(formal) if isinstance(parent, FatPtr)]
            parents = [parent for parent in parents if parameters <= set(get_nested_type_parameters(parent))]
            bindings = [(parent, choice) for parent, choice in product(parents, choices) if self.matches(choice, parent)]
            matches = [self.specialize([parent], [choice], formal) for parent, choice in bindings]
            matches = list(dict.fromkeys(matches))
        return matches[0] if len(matches) == 1 else typ

    def validated_type(self, node_info, typ):
        if isinstance(typ, QualifiedType): typ = self.simplify_qualified_type(node_info, typ)
        if isinstance(typ, FatPtr) and typ.path == NoneAttr() and typ.cls.data in self.declared_aliases:
            _, meaning = self.get_declared_alias_definition(node_info, typ.cls.data)
            typ = self.instantiate_alias(node_info, typ.cls.data, meaning, typ.type_params)
        typ = self.simplify(typ)
        if not isinstance(typ, FatPtr): return typ
        cls = self.get_class(node_info, typ)
        if typ.type_params == NoneAttr() and len(cls.type_parameters) != 0:
            raise Exception(f"{node_info}: Wrong number of type parameters for {typ.cls.data}: expected {len(cls.type_parameters)}.")
        if typ.type_params != NoneAttr():
            if len(typ.type_params.data) != len(cls.type_parameters):
                raise Exception(f"{node_info}: Wrong number of type parameters for {typ.cls.data}: expected {len(cls.type_parameters)}.")
            bounds = cls.resolved_bounds()
            if not self.bounds_hold(bounds, cls.type_parameters, typ.type_params.data):
                raise Exception(f"{node_info}: Class {cls.name} cannot be instantiated with types {[*typ.type_params.data]}")
        return FatPtr.with_path(typ, logical_module_path(cls.info.filepath), cls.module_id)

    def visible_type(self, info, typ):
        self.comp_unit.repository.check_type_use(self.comp_unit, info, typ)
        return typ

    def simplify_qualified_type(self, node_info, typ):
        resolved = self.comp_unit.repository.qualified_type_export(self.comp_unit, node_info, typ)
        if isinstance(resolved, ResolvedAliasExport):
            return self.instantiate_alias(node_info, typ.text(), resolved.resolved_meaning(node_info), typ.type_params)
        definition = resolved.definition
        definition.ensure_type_conformant(node_info)
        return ClassType([definition.type().cls, typ.type_params, StringAttr(str(resolved.path)), StringAttr(str(definition.module_id))])

    def subtype_inner(self, left, right):
        if self.simplify(left) != left:
            #print(f"simplifying lhs {left} because {self.simplify(left)} != {left}")
            return self.subtype(self.simplify(left), right)
        if self.simplify(right) != right:
            #print(f"simplifying lhs {right} because {self.simplify(right)} != {right}")
            return self.subtype(left, self.simplify(right))
        if left == right: return True
        if isinstance(right, Any): return True
        if isinstance(left, Nothing): return True
        if isinstance(right, SelfType):
            return isinstance(left, SelfType) and self.subtype(left.upper(), right.upper())
        if isinstance(left, SelfType): return self.subtype(left.upper(), right)
        if isinstance(left, Integer) and isinstance(right, Integer):
            return left == right
        if isinstance(left, Union): return all(self.subtype(t, right) for t in left.types.data)
        if isinstance(right, Intersection): return all(self.subtype(left, t) for t in right.types.data)
        if isinstance(right, Union): return any(self.subtype(left, t) for t in right.types.data)
        if isinstance(left, Intersection): return any(self.subtype(t, right) for t in left.types.data)
        if isinstance(left, Tuple) and isinstance(right, Tuple):
            same_len = len(left.types.data) == len(right.types.data)
            return same_len and all(self.subtype(a,b) for a,b in zip(left.types.data, right.types.data))
        if isinstance(left, Function) or isinstance(left, Coroutine):
            if not (isinstance(right, Function) or isinstance(right, Coroutine)): return False
            left_uses = left.uses.data if isinstance(left, Function) else {}
            right_uses = right.uses.data if isinstance(right, Function) else {}
            if left_uses != right_uses: return False
            same_signature = left.param_types == right.param_types and left.return_type == right.return_type
            if isinstance(right, Function) and not self.function_regions_match(left, right): return False
            if left_uses: return same_signature
            covariant_return = self.subtype(left.return_type, right.return_type)
            same_arity = len(left.param_types) == len(right.param_types)
            contravariant_parameters = all(self.subtype(b, a) for (a,b) in zip(left.param_types, right.param_types))
            is_subtype = covariant_return and same_arity and contravariant_parameters
            #print(f"{left} is {'' if is_subtype else 'not '} a subtype of {right}")
            return is_subtype
        if isinstance(left, TypeParameter): return self.subtype(self.bounds.get(left, Any()), right)
        if isinstance(right, TypeParameter): return left == right
        if isinstance(right, FatPtr):
            if isinstance(left, FatPtr) and left.path == NoneAttr() and left.cls.data not in self.classes: return False
            candidates = (ancestor for ancestor in self.ancestors(left) if self.nominal_subtype(ancestor, right))
            if not isinstance(left, FatPtr): return next(candidates, None) is not None
            cls = self.get_class(None, left)
            return any(cls.admits(self, left, ancestor.symbol()) for ancestor in candidates)
        if isinstance(left, Tuple):
            if not isinstance(right, Tuple): return False
            return len(left.types) == len(right.types) and all(self.subtype(a, b) for (a, b) in zip(left.types, right.types))
        if isinstance(right, Tuple): return False
        if isinstance(right, Function) or isinstance(right, Coroutine): return False
        return left == right

    def nominal_subtype(self, left, right):
        if not isinstance(left, FatPtr) or left.cls != right.cls or left.path != right.path: return False
        if left.type_params == right.type_params: return True
        if left.type_params == NoneAttr() or right.type_params == NoneAttr(): return False
        variances = self.get_class(None, right).definition.variances
        if len(left.type_params) != len(right.type_params): return False
        for a, b, variance in zip(left.type_params, right.type_params, variances):
            if variance == 0 and a != b: return False
            if variance > 0 and not self.subtype(a, b): return False
            if variance < 0 and not self.subtype(b, a): return False
        return True

    def subtype(self, left, right):
        cache_key = self.cache_key
        cache = self.caches.get(cache_key)
        pair = (left, right)
        result = cache.subtype.get(pair) if cache is not None else None
        if result is not None: return result
        if pair in self.active_subtypes: return False
        self.active_subtypes.add(pair)
        try:
            result = self.subtype_inner(left, right)
        finally:
            self.active_subtypes.remove(pair)
        if cache is None: self.caches[cache_key] = TypeCache.empty()
        self.caches[cache_key].subtype[pair] = result
        return result

    def tests_presence(self, source, target):
        if not isinstance(source, Union) or Nil() not in source.types.data: return False
        if target == Nil() or target == Any(): return False
        if isinstance(target, TypeParameter) and not self.subtype(target, FatPtr.basic("Object")): return False
        return all(member == Nil() or self.subtype(member, target) for member in source.types.data)

    def strict_subtype(self, left, right):
        return self.subtype(left, right) and not self.subtype(right, left)

    def matches(self, left, right):
        if isinstance(left, QualifiedType):
            left = self.simplify(left)
        if isinstance(right, QualifiedType):
            right = self.simplify(right)
        cache_key = self.cache_key
        cache = self.caches.get(cache_key)
        result = cache.matches.get((left, right)) if cache is not None else None
        if result is not None: return result
        result = self.matches_inner(left, right)
        if cache is None: self.caches[cache_key] = TypeCache.empty()
        self.caches[cache_key].matches[(left, right)] = result
        #modifier = "not " if not result else ""
        #print(f"{left} does {modifier}match {right}")
        return result

    def convertible(self, left, right):
        """Value conversions are separate from subtype and generic-bound conformance."""
        left, right = self.simplify(left), self.simplify(right)
        if self.subtype(left, right): return True
        if isinstance(left, TypeParameter): return self.convertible(self.bound(left), right)
        if isinstance(left, Integer) and isinstance(right, Integer):
            return left.signedness == right.signedness and left.bitwidth <= right.bitwidth
        if isinstance(left, Float) and isinstance(right, Float): return left.bitwidth <= right.bitwidth
        if isinstance(left, Union): return all(self.convertible(typ, right) for typ in left.types.data)
        if isinstance(right, Union): return any(self.convertible(left, typ) for typ in right.types.data)
        if isinstance(left, Tuple) and isinstance(right, Tuple):
            return len(left.types) == len(right.types) and all(self.convertible(a, b) for a, b in zip(left.types, right.types))
        if isinstance(left, Function) and isinstance(right, Function):
            if tuple(left.uses.data.items()) != tuple(right.uses.data.items()): return False
            if not self.function_regions_match(left, right): return False
            if len(left.param_types) != len(right.param_types): return False
            # Numeric adaptations leave the input/output region frame and continuation cell unchanged.
            changes = ((a, b) for a, b in zip(left.signature_types, right.signature_types) if a != b)
            numeric = (Integer, Float)
            if left.uses.data and any(not isinstance(a, numeric) or not isinstance(b, numeric) for a, b in changes): return False
            params = all(self.convertible(b, a) for a, b in zip(left.param_types, right.param_types))
            return params and self.convertible(left.return_type, right.return_type)
        return False

    def union_pairs(self, left, right):
        remaining = [*right.types.data]
        left_types = left.types.data if isinstance(left, Union) else (left,)
        pairs = []
        for left_type in left_types:
            match = next((typ for typ in remaining if self.matches(left_type, typ) or self.subtype(left_type, typ)), None)
            if match is None: return None
            remaining.remove(match)
            pairs.append((left_type, match))
        return pairs

    # is lhs a valid instantiation of rhs?
    def matches_inner(self, left, right):
        if isinstance(right, SelfType): return self.subtype(left, right)
        if isinstance(left, SelfType) and isinstance(right, FatPtr): return self.matches(left.upper(), right)
        if isinstance(left, FatPtr) and isinstance(right, FatPtr):
            left_path = logical_module_path(self.get_class(None, left).info.filepath) if left.cls.data in self.classes else left.path
            right_path = logical_module_path(self.get_class(None, right).info.filepath) if right.cls.data in self.classes else right.path
            if left.cls != right.cls or left_path != right_path: return False
            if left.type_params == NoneAttr() and right.type_params == NoneAttr(): return True
            if left.type_params == NoneAttr() or right.type_params == NoneAttr(): return False
            return all(self.matches(l,r) for (l,r) in zip(left.type_params.data, right.type_params.data))
        if isinstance(right, Union): return self.union_pairs(left, right) is not None
        if isinstance(left, Buffer) and isinstance(right, Buffer):
            return self.matches(left.elem_type, right.elem_type)
        if isinstance(left, Coro) and isinstance(right, Coro):
            return self.matches(left.input_type, right.input_type)
        if isinstance(right, TypeParameter): return True
        if isinstance(left, Tuple) and isinstance(right, Tuple):
            same_len = len(left.types.data) == len(right.types.data)
            return same_len and all(self.matches(l,r) for (l,r) in zip(left.types.data, right.types.data))
        if isinstance(left, Function) and isinstance(right, Function):
            if left.uses.data.keys() != right.uses.data.keys(): return False
            if not all(self.matches(left.uses.data[name], typ) for name, typ in right.uses.data.items()): return False
            same_len = len(left.param_types.data) == len(right.param_types.data)
            matched_return = self.matches(left.return_type, right.return_type)
            matched_params = same_len and all(self.matches(l,r) for (l,r) in zip(left.param_types.data, right.param_types.data))
            regions_match = self.function_regions_match(left, right)
            return matched_return and matched_params and regions_match
        return left == right

    # Given that lhs is a valid instantiation of rhs, add the aliases needed to transform rhs into lhs
    def substitute(self, left, right):
        left = next(anc for anc in self.ancestors(left) if self.matches(anc, right))
        if isinstance(right, Union): return [self.substitute(l,r) for (l,r) in self.union_pairs(left, right)]
        if isinstance(right, TypeParameter) and left != right: return self.add_alias(right, left)
        if isinstance(right, Buffer): return self.substitute(left.elem_type, right.elem_type)
        if isinstance(right, Coro): return self.substitute(left.input_type, right.input_type)
        if isinstance(right, FatPtr) and right.type_params == NoneAttr(): return None
        if isinstance(right, FatPtr): return [self.substitute(l,r) for (l,r) in zip(left.type_params.data, right.type_params.data)]
        if isinstance(right, Tuple): return [self.substitute(l,r) for (l,r) in zip(left.types.data, right.types.data)]
        if isinstance(right, Function):
            [self.substitute(l,r) for (l,r) in zip(left.param_types.data, right.param_types.data)]
            for name, typ in right.uses.data.items(): self.substitute(left.uses.data[name], typ)
            return self.substitute(left.return_type, right.return_type)
        return None

    # Union alternatives can select an inherited match rather than the concrete type itself.
    def substitute_random(self, new, old) -> dict:
        if not self.matches(new, old):
            ancestor = next((typ for typ in self.ancestors(new) if self.matches(typ, old)), None)
            if ancestor is None: raise Exception(f'{new} does not match {old}')
            new = ancestor
        if isinstance(old, Union):
            return {k:v for k,v in chain.from_iterable(self.substitute_random(l,r).items() for (l,r) in self.union_pairs(new, old))}
        if isinstance(old, TypeParameter):
            rand_name = FatPtr.basic(random_letters(10))
            self.add_alias(old, rand_name)
            return {rand_name:new}
        if isinstance(old, Buffer):
            return self.substitute_random(new.elem_type, old.elem_type)
        if isinstance(old, Coro):
            return self.substitute_random(new.input_type, old.input_type)
        if isinstance(old, FatPtr) and old.type_params == NoneAttr():
            return {}
        if isinstance(old, FatPtr):
            zipped = zip(new.type_params.data, old.type_params.data)
            return {k:v for k,v in chain.from_iterable(self.substitute_random(l,r).items() for (l,r) in zipped)}
        if isinstance(old, Tuple):
            zipped = zip(new.types.data, old.types.data)
            return {k:v for k,v in chain.from_iterable(self.substitute_random(l,r).items() for (l,r) in zipped)}
        if isinstance(old, Function):
            new_types = [new.return_type, *new.param_types.data, *new.uses.data.values()]
            old_types = [old.return_type, *old.param_types.data, *old.uses.data.values()]
            zipped = zip(new_types, old_types)
            return {k:v for k,v in chain.from_iterable(self.substitute_random(l,r).items() for (l,r) in zipped)}
        return {}

    # Simplify the target type given the implicit mapping between formal types and concrete types
    def specialize(self, formal_types, concrete_types, target_type):
        temp_env = TypeEnvironment(self)

        # formal types are obtained from the formal param / return types of a method
        # Or from the formal type parameters of a class
        # concrete types are obtained from the argument types and receiver type

        # for each formal/concrete pair,
        # map each replaced type parameter to a random name

        # then, simplify the target type to be in terms of the those random names

        # remove the previously added mappings
        # Add mapping from the random names to the concrete type parameters
        # Simplify the target in terms of the new mapping

        mapping = {}
        for ct, ft in zip(concrete_types, formal_types):
            #if not temp_env.matches(ct, ft):
            #    raise Exception(f"{ct} does not match {ft}")
            # substitute ct for ft
            mapping = mapping | temp_env.substitute_random(ct, ft)

        target_type = temp_env.simplify(target_type)
        temp_env = TypeEnvironment(self)
        for rand_name, concrete_type in mapping.items():
            temp_env.add_alias(rand_name, concrete_type)
        result = temp_env.simplify(target_type)
        #print(f"specialized {target_type} to {result} given formal types {formal_types} and concrete types {concrete_types}")
        return result

    def ancestors(self, typ: TypeAttribute) -> list:
        if isinstance(typ, QualifiedType):
            typ = self.simplify(typ)
        cache_key = self.cache_key
        cache = self.caches.get(cache_key)
        result = cache.ancestors.get(typ) if cache is not None else None
        if result is not None: return result
        result = self.ancestors_inner(typ)
        #print(f"ancestors of {typ} are {result}")
        if cache is None: self.caches[cache_key] = TypeCache.empty()
        self.caches[cache_key].ancestors[typ] = result
        return result

    def ancestors_inner(self, typ: TypeAttribute) -> list:
        if isinstance(typ, SelfType): return [typ, *self.ancestors(typ.upper())]
        if typ == Any(): return [typ]
        if typ == Nil(): return [typ, Any()]
        if isinstance(typ, Function):
            obj_type = self.visible_fatptr(None, "Object")
            if typ.uses.data or typ.relations != NoneAttr(): return [typ, obj_type, Any()]
            ret_ancestors = self.ancestors(typ.return_type)
            funcs = [Function.make(typ.param_types, typ.yield_type, ret) for ret in ret_ancestors]
            return [*funcs, obj_type, Any()]
        if is_builtin(typ) and self.primitive_class(typ) is not None:
            return self.primitive_class(typ).ancestors()
        if is_builtin(typ):
            obj_type = self.visible_fatptr(None, "Object")
            return [typ, obj_type, Any()]
        if isinstance(typ, Union):
            ancestors = [self.ancestors(element) for element in typ.types.data]
            prod = product(*ancestors)
            return [self.simplify(Union.from_list([*tup])) for tup in prod]
        if isinstance(typ, Intersection): return list(dict.fromkeys(chain.from_iterable(self.ancestors(t) for t in typ.types)))
        if isinstance(typ, FatPtr):
            original_type = typ
            typ = self.simplify(typ)
            
            cls = self.get_class(None, typ)
            cls.ensure_ancestry_conformant(None)
            temp_env = TypeEnvironment(self)
            temp_env.aliases = {}
            temp_env.refresh_key()
            typ = temp_env.simplify(typ)

            supertypes = [sup for sup in cls.direct_supertypes() if isinstance(sup, FatPtr)]
            formal_types = [cls.type(), *(self.get_class(None, sup).type() for sup in supertypes)]
            concrete_types = [typ, *supertypes]
            ancestors = [temp_env.specialize(formal_types, concrete_types, anc) for anc in cls.ancestors()]
            ancestors = [self.simplify(anc) for anc in ancestors]
            #print(f"ancestors of {original_type} are {ancestors}")
            return ancestors

        if isinstance(typ, TypeParameter): return [typ, *self.ancestors(self.bound(typ))]
        raise Exception(f"can't find ancestors for {typ}")

    # remove all aliases from type parameters to concrete types
    def deconcretize(self):
        aliases = self.aliases.copy()
        for k,v in aliases.items():
            if not isinstance(k, TypeParameter): continue
            if isinstance(v, TypeParameter): continue
            self.remove_alias(k)

    # Simplify a type to Disjunctive Normal Form (DNF)
    def simplify(self, typ: TypeAttribute) -> TypeAttribute:
        #print(f"simplifying {typ}")
        cache_key = self.cache_key
        cache = self.caches.get(cache_key)
        result = cache.simplify.get(typ) if cache is not None else None
        #print(f"simplified {typ} to {self.simplify_cache[cache_key]}")
        if result is not None: return result
        result = self.simplify_inner(typ)
        if cache is None: self.caches[cache_key] = TypeCache.empty()
        self.caches[cache_key].simplify[typ] = result
        #print(f"simplified {typ} to {self.simplify_cache[cache_key]}")
        return result

    def simplify_inner(self, typ: TypeAttribute) -> TypeAttribute:

        if typ in self.aliases: return self.simplify(self.aliases[typ])
        if isinstance(typ, SelfType): return SelfType.of(self.simplify(typ.upper()))
        if isinstance(typ, QualifiedType):
            return self.simplify_qualified_type(None, typ)

        if isinstance(typ, FatPtr) and typ.path == NoneAttr() and typ.cls.data in self.declared_aliases:
            _, meaning = self.get_declared_alias_definition(None, typ.cls.data)
            return self.instantiate_alias(None, typ.cls.data, meaning, typ.type_params)

        if isinstance(typ, FatPtr) and FatPtr.basic(typ.cls.data) in self.aliases:
            meaning = self.aliases[FatPtr.basic(typ.cls.data)]
            cls = self.get_class(None, meaning) if meaning.cls.data in self.classes else None
            path = logical_module_path(cls.info.filepath) if cls else typ.path
            fatptr = FatPtr.generic(meaning.cls.data, [] if typ.type_params == NoneAttr() else typ.type_params.data)
            return FatPtr.with_path(fatptr, path, cls.module_id if cls else typ.module)

        if isinstance(typ, FatPtr) and typ.type_params != NoneAttr():
            cls = self.get_class(None, typ) if typ.cls.data in self.classes else None
            path = StringAttr(str(logical_module_path(cls.info.filepath))) if cls else typ.path
            module = StringAttr(str(cls.module_id)) if cls else typ.module
            return ClassType([typ.cls, ArrayAttr([self.simplify(t) for t in typ.type_params.data]), path, module])

        if isinstance(typ, FatPtr) and typ.cls.data in self.classes:
            cls = self.get_class(None, typ)
            path = logical_module_path(cls.info.filepath)
            return FatPtr.with_path(typ, path, cls.module_id)

        if isinstance(typ, Buffer): return Buffer([self.simplify(typ.elem_type)])
        if isinstance(typ, Coro): return Coro(self.simplify(typ.input_type))

        if isinstance(typ, Tuple):
            return Tuple([ArrayAttr([self.simplify(t) for t in typ.types.data])])

        if isinstance(typ, Function):
            new_param_types = ArrayAttr([self.simplify(t) for t in typ.param_types.data])
            new_return_type = self.simplify(typ.return_type)
            new_yield_type = self.simplify(typ.yield_type)
            #print(f"simplified {typ} to {Function([new_param_types, new_yield_type, new_return_type])}")
            uses = DictionaryAttr({name:self.simplify(value) for name, value in typ.uses.data.items()})
            guards = {fact:condition.mapped(self.simplify) for fact, condition in decode_guards(typ.guards).items()}
            signature = [new_param_types, new_yield_type, new_return_type, uses, typ.relations, typ.region_merges, typ.alias_groups]
            return Function([*signature, encode_guards(guards)])

        if isinstance(typ, Union):
            simplified = map(self.simplify, typ.types.data)
            # These members also spell symbols in separately compiled vtables.
            parts = (part.types.data if isinstance(part, Union) else [part] for part in simplified)
            members = dict.fromkeys(t for t in chain.from_iterable(parts) if not isinstance(t, Nothing))
            remaining = [t for t in members if not any(self.strict_subtype(t, other) for other in members)]
            if not remaining: return Nothing()
            if len(remaining) == 1: return remaining[0]
            return Union.from_list(sorted(remaining, key=lambda t: isinstance(t, Nil)))
        
        if isinstance(typ, Intersection):
            # Flatten nested intersections before distributing over unions.
            # Otherwise the product can recreate the same intersection.
            parts = map(self.simplify, typ.types.data)
            groups = (part.types.data if isinstance(part, Intersection) else (part,) for part in parts)
            simplified = set(chain.from_iterable(groups))
            if Nothing() in simplified: return Nothing()
            simplified.discard(Any())
            if not simplified: return Any()
            if len(simplified) == 1: return next(iter(simplified))
            simplified = {t for t in simplified if not isinstance(t, Nothing)} # remove Nothing types
            simplified = {t for t in simplified if not any(self.strict_subtype(other, t) for other in simplified)}
            nominal = all(isinstance(t, (FatPtr, TypeParameter)) for t in simplified)
            if nominal: return next(iter(simplified)) if len(simplified) == 1 else Intersection.from_list(list(simplified))
            
            if all(is_non_algebraic(t) for t in simplified): # if all types in the intersection are non-algebraic (not union or intersection)
                if len(list(simplified)) == 1: return list(simplified)[0] # an intersection of one type is just that type
                return Nothing() # an intersection of disjoint types is Nothing

            unions = [t.types.data if isinstance(t, Union) else [t] for t in simplified]
            distributed = {Intersection.from_list(list(prod)) for prod in product(*unions)} # distribute intersections across unions
            flattened = {item for d in distributed for item in (d.types.data if len(d.types.data) == 1 else [d])}
            return self.simplify(Union.from_list(list(flattened)))

        return typ

    def can_capture(self, handlers):
        types = [self.simplify(typ) for typ in handlers]
        types = [self.bound(typ) for typ in types]
        return any(self.get_class(None, typ).has_continuations() for typ in types if isinstance(typ, FatPtr))

    def handler_effects(self, uses, bound_types=None):
        facts = Constraints()
        types = uses if bound_types is None else bound_types
        for name, view in uses.items():
            if not self.can_capture((view,)): continue
            facts.add(("cont", "<", name))
            typ = self.simplify(types[name])
            if isinstance(typ, TypeParameter): typ = self.bound(typ)
            view = self.simplify(view)
            if isinstance(view, TypeParameter): view = self.bound(view)
            cls = self.get_class(None, typ)
            declared = cls.continuation_constraints(self, typ, (view,))
            facts = facts.union(declared.map({"self":name, "cont":"cont"}))
        return facts

    def function_constraints(self, typ, bound_types=None):
        stated = () if typ.relations == NoneAttr() else typ.relations
        relations = {tuple(part.data for part in fact) for fact in stated}
        merges = tuple(tuple(part.data for part in pair) for pair in typ.region_merges)
        groups = tuple(tuple(part.data for part in group) for group in typ.alias_groups)
        facts = Constraints(relations, alias_groups=groups, region_merges=merges, guards=decode_guards(typ.guards))
        facts = facts.specialize(self.simplify)
        roots = {f"arg${i}":param for i, param in enumerate(typ.param_types)} | typ.uses.data
        if typ.uses.data:
            facts.add(("cont", "==", "cont"))
            facts = facts.union(self.handler_effects(typ.uses.data, bound_types))
            roots["cont"] = Coro()
        if typ.return_type != Nothing(): roots["ret"] = typ.return_type
        for root, param in roots.items():
            if is_value_type(self.simplify(param)): continue
            facts = facts.union(self.constraints_of(param).map({"self":root}))
            facts.add((root, "==", root))
        return expand_alias_groups_for_types(self, facts, roots)

    def function_regions_match(self, source, target):
        if source == target: return True
        if target.relations == NoneAttr(): return True
        if not isinstance(source, Function) or source.relations == NoneAttr(): return False
        actual = self.function_constraints(source)
        expected = self.function_constraints(target)
        names = {name for left, _, right in expected._set for name in (left, right)}
        found = PointsToGraph(actual, names)
        required = PointsToGraph(expected, names)
        return found.is_covered_by(required, "function value", "function type")[0]

    def constraints_of(self, typ, resolving=frozenset()):
        typ = self.simplify(typ)
        constraints = Constraints()
        if isinstance(typ, FatPtr):
            return self.object_constraints(typ, resolving)
        if isinstance(typ, TypeParameter):
            return self.constraints_of(self.bound(typ), resolving)
        if isinstance(typ, Intersection):
            return constraints.union(*(self.constraints_of(t, resolving) for t in typ.types))
        if isinstance(typ, Union):
            return constraints.union(*(self.constraints_of(t, resolving) for t in typ.types.data))
        if isinstance(typ, Coro) and typ.input_type != Nothing() and not is_value_type(typ.input_type):
            constraints = self.constraints_of(typ.input_type, resolving).map({"self":"self.$input"})
            constraints.add(("self", "<", "self.$input"))
        if isinstance(typ, Coroutine):
            output_count = len(self.region_layout("ret", typ.return_type).slots)
            for i in range(output_count): constraints.add(("self", "<", f"self.$ret{i}"))
            for i in range(1, output_count): constraints.add(("self.$ret0", "==", f"self.$ret{i}"))
        return constraints

    def region_use(self, name, roots):
        root, *parts = name.split(".")
        typ = roots.get(root)
        if typ is None: return View()
        typ = self.simplify(typ)
        storage = Condition.references(typ)
        view = View(storage, storage, typ)
        for part in parts:
            view = self.region_part(view.typ, part)
            storage &= view.storage
        return View(view.references, storage, view.typ)

    def region_part(self, typ, part):
        if typ is None: return View()
        storage = Condition.references(typ)
        if isinstance(typ, Union):
            types = [member for member in typ.types if member != Nil()]
            if len(types) != 1: return View(Condition(), storage)
            typ = types[0]
        if isinstance(typ, TypeParameter): typ = self.bound(typ)
        if isinstance(typ, Tuple) and part.isdigit():
            member = typ.types.data[int(part)]
            return View(Condition.references(member), storage & Condition.references(member), member)
        if not isinstance(typ, FatPtr): return View(Condition(), storage)
        cls = self.get_class(None, typ)
        if part.startswith("$"):
            view = cls.region_view(part, typ, self)
            member = view if view is not None else region_member(self, typ, part)
            return View(Condition.references(view), storage, member)
        field = next((field for field in cls.fields() if field.declaration.name == "@" + part), None)
        if field is None: return View(Condition(), storage)
        member = self.specialize([cls.type()], [typ], field.type())
        return View(Condition.references(member), storage & Condition.references(member), member)

    def object_constraints(self, typ, resolving):
        cls = self.get_class(None, typ)
        cls.ensure_regions_conformant(None)
        cache = self.caches.get(self.cache_key)
        if cache is None:
            cache = TypeCache.empty()
            self.caches[self.cache_key] = cache
        key = (self.comp_unit, cls.info.filepath, typ, resolving)
        if key not in cache.constraints: cache.constraints[key] = self.object_constraints_inner(cls, typ, resolving)
        return cache.constraints[key].copy()

    def object_constraints_inner(self, cls, typ, resolving):
        previous = [item for item in resolving if isinstance(item, FatPtr) and item.cls == typ.cls and item.path == typ.path]
        if previous and not all(type_subterm(typ, item) for item in previous): return Constraints()
        if not previous and cls.symbol_name() in resolving: return Constraints()
        constraints = cls.all_constraints(resolving | {typ}, typ, self)
        if not constraints._set: return constraints
        views = tuple(self.return_regions(cls, typ))
        for root, result in views:
            children = self.constraints_of(result, resolving | {typ})
            constraints = constraints.union(children.map({"self":root}))
            projections = {root + child.removeprefix("self"):root for child in children.names() if child != "self"}
            constraints.projections.update(projections)
        graph = PointsToGraph(constraints, set())
        graph.transform_until_stable()
        grounded = {node for name, node in graph.var_mapping.items() if name == "self" or cls.can_get_region(name)}
        for root, _result in views:
            bounds = self.region_bounds(cls, root)
            paths = (name for name, owner in constraints.projections.items() if owner == root)
            unknown = (name for name in paths if graph.var_mapping.get(name) not in grounded)
            for name, bound in product(unknown, bounds): constraints.add((name, "<", bound))
        return constraints

    def return_regions(self, cls, typ):
        cache = self.caches.get(self.cache_key)
        if cache is None:
            cache = TypeCache.empty()
            self.caches[self.cache_key] = cache
        key = (cls.info.filepath, typ)
        if key not in cache.returns: cache.returns[key] = tuple(self.declared_return_regions(cls, typ))
        return cache.returns[key]

    def region_shape(self, typ):
        cache = self.caches.get(self.cache_key)
        if cache is None:
            cache = TypeCache.empty()
            self.caches[self.cache_key] = cache
        key = (self.get_class(None, typ).info.filepath, typ)
        if key not in cache.shapes: cache.shapes[key] = RegionShape.build(self, typ)
        return cache.shapes[key]

    def declared_return_regions(self, cls, typ):
        methods = (method for owner in (cls, *cls.my_ordering()) for method in owner.method_definitions)
        seen = set()
        for method in methods:
            definitions = (method, *method.overridden_methods())
            facts = {fact for definition in definitions for fact in definition.own_constraints()._set}
            pairs = ((left, right) for left, relation, right in facts if relation == "==")
            names = {right if left == "ret" else left if right == "ret" else "" for left, right in pairs}
            names = {name for name in names if name.startswith("self.$")}
            if not names: continue
            local = TypeEnvironment(method.defining_class.type_env)
            for param in method.type_params: local.add_alias(FatPtr.basic(param.label.data), param)
            result = local.simplify(method.return_type())
            if result is None or set(get_nested_type_parameters(result)) & set(method.type_params): continue
            owner = method.defining_class.cls
            ancestor = next(item for item in cls.ancestors() if isinstance(item, FatPtr) and item.cls == owner.type().cls)
            result = owner.type_env.specialize([owner.type()], [ancestor], result)
            result = cls.type_env.specialize([cls.type()], [typ], result)
            entries = {(name, result) for name in names} - seen
            seen.update(entries)
            yield from entries

    @staticmethod
    def region_bounds(cls, root):
        facts = Constraints().union(*(owner.region_constraints for owner in (cls, *cls.my_ordering())))
        graph = PointsToGraph(facts, set())
        graph.transform_until_stable()
        if root not in graph.var_mapping: return ["self"]
        region = graph.var_mapping[root]
        prefixes = tuple(name + "." for name, node in graph.var_mapping.items() if node == region)
        # A returned field may alias an external backing region; keep that bound.
        children = {node for node, names in graph.region_labels().items() if all(name.startswith(prefixes) for name in names)}
        targets = graph.graph.descendants(region) - children
        return [graph.region_name(node) for node in targets] or ["self"]

    def region_constraint_names(self, typ):
        typ = self.simplify(typ)
        if isinstance(typ, Union):
            names = [self.region_constraint_names(elem) for elem in typ.types.data if not isinstance(elem, Nil)]
            if not names: return set()
            return set.intersection(*names)
        constraints = self.constraints_of(typ)
        names = {name for lhs, _op, rhs in constraints._set for name in (lhs, rhs)}
        return {name for name in names if name.startswith("self.")}

    def region_layout(self, root, typ):
        typ = self.simplify(typ)
        if not typ or typ == Nothing() or is_value_type(typ): return RegionLayout((), ())
        root = normalize_constraint_name(root)
        type_facts = self.constraints_of(typ)
        suffixes = self.region_constraint_names(typ)
        names = (root, *(root + suffix.removeprefix("self") for suffix in sorted(suffixes)))
        facts = type_facts.map({"self":root})
        for name in names: facts.add((name, "==", name))
        graph = PointsToGraph(facts, set(names))
        graph.transform_until_stable()
        return RegionLayout.from_graph(names, graph)

    def return_region_layout(self, root, typ):
        layout = self.region_layout(root, typ)
        if layout.names or not typ or typ == Nothing() or is_value_type(typ): return layout
        # A boxed generic return keeps its ABI slot when this implementation specializes to a scalar.
        root = normalize_constraint_name(root)
        return RegionLayout((root,), (root,))

    def coroutine_layout(self, typ, arg_types=(), continuation=False):
        exchange = self.simplify(Union.from_list([Nil(), typ.yield_type])).base_typ()
        outputs = self.region_layout("ret", typ.return_type)
        args = [arg.base_typ() for arg in arg_types]
        return CoroLayout.make(exchange, typ.return_type.base_typ(), args, len(outputs.slots) + int(continuation))

@dataclass
class Constraints:
    _set: set[tuple[str, str, str]]
    all_alias: bool
    no_alias: bool
    alias_groups: tuple[tuple[str, ...], ...]
    region_merges: tuple[tuple[str, str], ...]
    projections: dict[str, str]
    guards: dict[tuple[str, str, str], Condition]
    annotations: tuple = field(default=(), compare=False, repr=False)

    def __init__(self, sett=None, all_alias=False, no_alias=False, alias_groups=(), region_merges=(), projections=None, guards=None):
        self._set = sett if sett else set()
        self.all_alias = all_alias
        self.no_alias = no_alias
        groups = ((normalize_constraint_name(root) for root in group) for group in alias_groups)
        # Repeated scope merges must not multiply identical symbolic alias groups.
        self.alias_groups = tuple(dict.fromkeys(tuple(dict.fromkeys(group)) for group in groups))
        merges = ((normalize_constraint_name(source), normalize_constraint_name(target)) for source, target in region_merges)
        self.region_merges = tuple(dict.fromkeys(merges))
        self.projections = dict(projections or {})
        self.guards = dict(guards or {})
        # Written terms belong to the declaration, not to derived semantic constraints.
        self.annotations = ()

    def names(self):
        return {name for lhs, _op, rhs in self._set for name in (lhs, rhs)}

    def record(self, triple, condition=Condition()):
        if not condition.terms: return
        if triple in self._set: condition |= self.guards.get(triple, Condition())
        self._set.add(triple)
        if condition.unconditional: self.guards.pop(triple, None)
        else: self.guards[triple] = condition

    def add(self, triple, condition=Condition()):
        triple = (normalize_constraint_name(triple[0]), triple[1], normalize_constraint_name(triple[2]))
        self.record(triple, condition)
        
        # add implicit constraints ensuring that foo < foo.bar for lhs and rhs
        lhs, op, rhs = triple
        for i, section in enumerate(lhs.split(".")):
            if i == len(lhs.split(".")) - 1: break
            owner = (".".join(lhs.split(".")[:(i + 1)]), "<", ".".join(lhs.split(".")[:(i + 2)]))
            if owner != triple: self.record(owner, condition)
        for i, section in enumerate(rhs.split(".")):
            if i == len(rhs.split(".")) - 1: break
            owner = (".".join(rhs.split(".")[:(i + 1)]), "<", ".".join(rhs.split(".")[:(i + 2)]))
            if owner != triple: self.record(owner, condition)

    def roots(self):
        names = {name for lhs, _op, rhs in self._set for name in (lhs, rhs)}
        names.update(root for group in self.alias_groups for root in group)
        return {name.split(".")[0] for name in names}

    def relates(self, root):
        pairs = [(lhs, rhs) for lhs, _op, rhs in self._set if lhs != rhs]
        names = chain.from_iterable((*pairs, *self.alias_groups, *self.region_merges))
        return self.all_alias or any(name.split(".")[0] == root for name in names)

    def merge_regions(self, source, target):
        merge = (normalize_constraint_name(source), normalize_constraint_name(target))
        self.region_merges = tuple(dict.fromkeys((*self.region_merges, merge)))

    def map(self, mapping):
        new_set = set()
        guards = {}
        for lhs, op, rhs in self._set:
            lhs_split = lhs.split(".")
            rhs_split = rhs.split(".")
            lhs_split[0] = mapping[lhs_split[0]]
            rhs_split[0] = mapping[rhs_split[0]]
            new_lhs = normalize_constraint_name(".".join(lhs_split))
            new_rhs = normalize_constraint_name(".".join(rhs_split))
            mapped = (new_lhs, op, new_rhs)
            condition = self.guards.get((lhs, op, rhs), Condition())
            if mapped in new_set: condition |= guards.get(mapped, Condition())
            new_set.add(mapped)
            if not condition.unconditional: guards[mapped] = condition
            else: guards.pop(mapped, None)
        new_groups = tuple(tuple(self.map_name(root, mapping) for root in group) for group in self.alias_groups)
        new_merges = tuple((self.map_name(source, mapping), self.map_name(target, mapping)) for source, target in self.region_merges)
        projections = {self.map_name(name, mapping):self.map_name(root, mapping) for name, root in self.projections.items()}
        return Constraints(new_set, self.all_alias, self.no_alias, new_groups, new_merges, projections, guards)

    def map_name(self, name, mapping):
        parts = name.split(".")
        parts[0] = mapping[parts[0]]
        return normalize_constraint_name(".".join(parts))

    def prune(self, names):
        names = set(names)
        pruned = {(lhs, op, rhs) for lhs, op, rhs in self._set if lhs not in names and rhs not in names}
        groups = tuple(tuple(root for root in group if root not in names) for group in self.alias_groups)
        groups = tuple(group for group in groups if group)
        merges = tuple((source, target) for source, target in self.region_merges if source not in names and target not in names)
        projections = {name:root for name, root in self.projections.items() if name not in names and root not in names}
        guards = {fact:condition for fact, condition in self.guards.items() if fact in pruned}
        return Constraints(pruned, self.all_alias, self.no_alias, groups, merges, projections, guards)

    def prune_roots(self, roots):
        roots = set(roots)
        prefixes = tuple(f"{root}." for root in roots)
        pairs = ((lhs, rhs) for lhs, _op, rhs in self._set)
        names = chain.from_iterable(chain(pairs, self.alias_groups, self.region_merges))
        return self.prune(name for name in names if name in roots or name.startswith(prefixes))

    def final(self):
        return self

    def __contains__(self, item):
        return item in self._set

    def remove(self, item):
        self._set.remove(item)
        self.guards.pop(item, None)

    def copy(self):
        result = Constraints(self._set.copy(), self.all_alias, self.no_alias, self.alias_groups, self.region_merges, self.projections)
        result.guards = self.guards.copy()
        return result

    def projected(self, names):
        names = set(names)
        projections = {name:root for name, root in self.projections.items() if name in names}
        result = Constraints(projections=projections)
        equalities = {fact for fact in self._set if fact[1] == "=="}
        for source, targets in reachability(equalities, self.guards, names).items():
            for target in names & targets.keys(): result.record((source, "==", target), targets[target])
        for source, targets in reachability(self._set, self.guards, names).items():
            result.record((source, "==", source))
            for target in (names & targets.keys()) - {source}: result.record((source, "<", target), targets[target])
        return result

    def facts_only(self):
        result = self.copy()
        result.all_alias = result.no_alias = False
        result.alias_groups = ()
        return result

    def union(self, *others):
        all_alias = self.all_alias or any(other.all_alias for other in others)
        no_alias = (not all_alias) and self.no_alias or any(other.no_alias for other in others)
        alias_groups = (*self.alias_groups, *chain.from_iterable(other.alias_groups for other in others))
        region_merges = (*self.region_merges, *chain.from_iterable(other.region_merges for other in others))
        projections = self.projections.copy()
        for other in others: projections.update(other.projections)
        if not any(source.guards for source in (self, *others)):
            facts = set.union(self._set, *(other._set for other in others))
            return Constraints(facts, all_alias, no_alias, alias_groups, region_merges, projections)
        result = Constraints(set(), all_alias, no_alias, alias_groups, region_merges, projections)
        for source in (self, *others):
            for fact in source._set: result.record(fact, source.guards.get(fact, Condition()))
        return result

    @property
    def parameters(self):
        return frozenset().union(*(condition.parameters for condition in self.guards.values()))

    def evaluated(self, values=()):
        result = self.copy()
        result._set = {fact for fact in self._set if self.guards.get(fact, Condition()).active(values)}
        result.guards = {}
        return result

    def specialize(self, resolve):
        if not self.guards: return self.copy()
        result = self.copy()
        result._set = set()
        result.guards = {}
        for fact in self._set: result.record(fact, self.guards.get(fact, Condition()).mapped(resolve))
        return result

    def typed(self, type_env, roots):
        result = self.copy()
        result._set = set()
        result.guards = {}
        names = {name:type_env.region_use(name, roots) for name in self.names()}
        for fact in self._set:
            left, operator, right = fact
            condition = self.guards.get(fact, Condition()).mapped(type_env.simplify)
            condition &= names[left].storage & names[right].storage
            ownership = right.rpartition(".")[0] == left
            if operator == "<" and not ownership: condition &= names[left].references & names[right].references
            result.record(fact, condition)
        return result

    def expose(self, projections):
        self.projections.update(projections)
        graph = PointsToGraph(self, set())
        graph.region_merges = ()
        graph.transform_until_stable()
        paths = reachability(self._set, self.guards, set(projections.values())) if self.guards else None
        labels = graph.region_labels()
        nodes = {graph.var_mapping[name] for name in projections if name in graph.var_mapping}
        nodes = {node for node in nodes if graph.projected_group(labels[node])}
        bounds = []
        for name, root in projections.items():
            node = graph.var_mapping.get(name)
            if node not in nodes or root not in graph.var_mapping: continue
            reachable = graph.graph.descendants(graph.var_mapping[root]) - {node, *nodes}
            external = (target for target in reachable if not any(alias.startswith(root + ".") for alias in labels[target]))
            bounds.extend((name, root, labels[target]) for target in external)
        for name, root, aliases in bounds:
            conditions = (paths[root].get(alias, Condition(frozenset())) for alias in aliases) if paths is not None else ()
            condition = Condition.any(conditions) if paths is not None else Condition()
            self.add((name, "<", min(aliases)), condition)
        return self

@dataclass(frozen=True)
class RegionAnnotation:
    line: int
    facts: Constraints
    text: str

    @property
    def equality(self):
        return any(op == "==" for _lhs, op, _rhs in self.facts._set)


class RegionWarning(UserWarning):
    pass


def scoped_all_alias_constraints(type_env, roots, known_names=()):
    facts = Constraints()
    names = set()
    for name, typ in roots:
        name = normalize_constraint_name(name)
        if typ and is_value_type(type_env.simplify(typ)): continue
        names.add(name)
        names.update(candidate for candidate in known_names if candidate.startswith(f"{name}."))
        if not typ: continue
        type_facts = type_env.constraints_of(typ).map({"self":name})
        facts = facts.union(type_facts)
        for lhs, _op, rhs in type_facts._set:
            names.add(lhs)
            names.add(rhs)
    for name in names: facts.add((name, "==", name))
    # The identity facts above already recorded every path's owner constraints.
    ordered = map(normalize_constraint_name, sorted(names))
    for lhs, rhs in combinations(ordered, 2): facts.record((lhs, "==", rhs))
    return facts

def expand_alias_groups_for_types(type_env, facts, root_types):
    region_roots = ((root, typ) for root, typ in root_types.items() if typ and not is_value_type(type_env.simplify(typ)))
    type_facts = [type_env.constraints_of(typ).map({"self":root}) for root, typ in region_roots]
    known_names = {name for constraints in type_facts for lhs, _op, rhs in constraints._set for name in (lhs, rhs)}
    groups = ([(root, root_types.get(root)) for root in group] for group in facts.alias_groups)
    return facts.facts_only().union(*(scoped_all_alias_constraints(type_env, group, known_names) for group in groups))

def expand_alias_groups(scope, facts, root_types):
    return expand_alias_groups_for_types(scope.type_env, facts, root_types)

def expand_call_constraints(type_env, facts, root_types, default_roots):
    alias_groups = facts.alias_groups
    if facts.all_alias: alias_groups = (*alias_groups, tuple(default_roots))
    expanded = facts.facts_only()
    for root, typ in root_types.items():
        if not typ or is_value_type(type_env.simplify(typ)): continue
        expanded = expanded.union(type_env.constraints_of(typ).map({"self":root}))
        expanded.add((root, "==", root))
    known_names = {name for lhs, _op, rhs in expanded._set for name in (lhs, rhs)}
    groups = ([(root, root_types.get(root)) for root in group] for group in alias_groups)
    return expanded.union(*(scoped_all_alias_constraints(type_env, group, known_names) for group in groups))

def type_region_param_names(scope, root, typ):
    root = normalize_constraint_name(root)
    names = [root]
    for name in sorted(scope.type_env.region_constraint_names(typ)):
        names.append(root + name.removeprefix("self"))
    return names

@dataclass(frozen=True)
class RegionLayout:
    names: tuple[str, ...]
    slots: tuple[str, ...]

    @classmethod
    def from_graph(cls, names, graph):
        slots = {}
        for name in names: slots.setdefault(graph.var_mapping[name], name)
        return cls(tuple(names), tuple(slots.values()))

def init_output_region_layout(scope, root, typ, params):
    layout = scope.type_env.region_layout(root, typ)
    if not layout.names: return layout

    root = normalize_constraint_name(root)
    cls = scope.get_class(None, scope.simplify(typ))
    initialized = (normalize_constraint_name(param.name).removeprefix("self.") for param in params if param.name.startswith("@"))
    initialized_roots = {f"{root}.{name}" for name in initialized}
    nullable = {f"{root}.{field.declaration.name[1:]}" for field in cls.fields() if nullable_fatptr(field.type())}
    # A nullable argument may supply no handle; its field still needs a root destination.
    required = nullable & initialized_roots
    facts = scope.type_env.constraints_of(typ).map({"self":root})
    fact_names = {name for lhs, _op, rhs in facts._set for name in (lhs, rhs)}
    initialized_names = {name for field in initialized_roots for name in fact_names if name == field or name.startswith(f"{field}.")}
    entry_names = {root, *initialized_roots, *initialized_names}
    for region in cls.all_regions():
        binding = cls.virtual_region_binding(region)
        bindings = (name.replace(root, "self", 1) for name in initialized_roots)
        visible = not binding or any(binding == name or binding.startswith(f"{name}.") for name in bindings)
        if visible: entry_names.add(f"{root}.{cls.region_suffix(region)}")

    for name in (*layout.names, *entry_names): facts.add((name, "==", name))
    graph = PointsToGraph(facts, set((*layout.names, *entry_names)))
    graph.transform_until_stable()
    entry_regions = {graph.var_mapping[name] for name in entry_names if name in graph.var_mapping}
    names = tuple(name for name in layout.names if name in required or graph.var_mapping[name] not in entry_regions)
    return RegionLayout.from_graph(names, graph)

def add_dispatch_region_facts(scope, roots, args, params):
    # Dispatch can narrow an argument just like an explicit type test.
    # Only that overload can see the additional fields on its parameter.
    for name, arg, param in zip(roots, args, params):
        if not isinstance(arg, FatPtr) or not isinstance(param, FatPtr): continue
        if scope.type_env.subtype(arg, param): continue
        add_downcast_region_facts(scope, name, arg, param)


def add_downcast_region_facts(scope, name, old_typ, new_typ):
    if old_typ == new_typ: return
    old_names = scope.type_env.region_constraint_names(old_typ)
    new_names = scope.type_env.region_constraint_names(new_typ)
    if new_names <= old_names: return
    names = {"self", *old_names, *new_names}
    facts = scope.type_env.constraints_of(new_typ).copy()
    for path in names: facts.add((path, "==", path))
    graph = PointsToGraph(facts, names)
    graph.transform_until_stable()
    known = {graph.var_mapping[path] for path in {"self", *old_names}}
    for path in sorted(new_names - old_names):
        region_name = f"{name}.{path.removeprefix('self.')}"
        if graph.var_mapping[path] not in known:
            # Share storage after resolving field aliases. Equating the objects here would
            # also equate obj.result with obj.hidden.result just because the names match.
            scope.points_to_facts.add((name, "<", region_name))
            scope.points_to_facts.merge_regions(region_name, name)
        scope.required_region_names.add(region_name)

@dataclass
class InsertionPoint:
    stmt: "Statement"
    op: "IRDLOperation"
    reg_name: str
    deferred: bool = False
    movable: bool = False

def add_insertion_points(insertion_points, stmt, points):
    if not points: return
    stmt_key = insertion_key(stmt)
    combined = {}
    for point in [*insertion_points.get(stmt_key, []), *points]:
        key = (point.op, point.reg_name)
        previous = combined.get(key)
        if previous and (not previous.deferred or point.deferred): continue
        combined[key] = point
    insertion_points[stmt_key] = list(combined.values())

def insertion_key(node):
    return (node.info.filepath, node.info.line_number, node.info.id)

def created_region_points(stmt, reg_name, live_result, deferred=False):
    if live_result: return (InsertionPoint(stmt, CreateRegionOp, reg_name, deferred),)
    return (
        InsertionPoint(stmt, CreateRegionOp, reg_name, deferred),
        InsertionPoint(stmt, RemoveRegionOp, reg_name),
    )

def add_expression_region_points(points_to_graph, insertion_points, stmt, expr, live_before, live_after):
    for capture in expr.created_ids & points_to_graph.captures:
        live = {name for table in (live_before, live_after) for name, alive in table.items() if alive}
        for name in live & points_to_graph.var_mapping.keys():
            if points_to_graph.var_mapping[name] == points_to_graph.var_mapping[capture]: continue
            points_to_graph.capture_facts.add((capture, "<", name))
    after_regions = points_to_graph.region_liveness(live_after)
    region_names = points_to_graph.region_names_for(expr.created_ids)
    deferred_names = points_to_graph.region_names_for(expr.deferred_region_ids)
    eager_names = points_to_graph.region_names_for(expr.created_ids - expr.deferred_region_ids)
    sources = live_before | dict.fromkeys(expr.temporary_ids, False)
    points = []
    for reg_name in sorted(region_names):
        if not reg_name: continue
        if points_to_graph.has_live_source(reg_name, sources): continue
        points_to_graph.created_region_names.add(reg_name)
        deferred = reg_name in deferred_names and reg_name not in eager_names
        if after_regions.get(reg_name, False):
            points.append(InsertionPoint(stmt, CreateRegionOp, reg_name, deferred))
            continue
        points.extend(created_region_points(stmt, reg_name, False, deferred))
    add_insertion_points(insertion_points, stmt, points)

class PointsToGraph:
    param_names: set
    graph: nx.DiGraph
    var_mapping: dict
    is_stable: bool

    def __init__(self, constraint_set, param_names):
        self.constraints = constraint_set.copy()
        names = {name for pair in constraint_set.region_merges for name in pair}
        facts = constraint_set.final()._set | {(name, "==", name) for name in names}
        g, var_mapping = create_constraint_graph(facts)
        self.graph = g
        self.var_mapping = var_mapping
        self.param_names = param_names.copy()
        self.region_merges = constraint_set.region_merges
        self.projections = constraint_set.projections.copy()
        self.is_stable = False
        self.lifetime_points = {}
        self.created_region_names = set()
        self.compactions = {}
        self.captures = set()
        self.context_handles = set()
        self.capture_facts = Constraints()

    @property
    def regions(self):
        return [v for v in self.var_mapping.values()]

    def region_insertion_points(self, stmt, before_tbl, after_tbl):
        after_liveness = self.region_liveness(after_tbl)
        before_liveness = self.region_liveness(before_tbl)
        key = insertion_key(stmt)
        self.lifetime_points[(key, "before")] = frozenset(name for name, live in before_liveness.items() if live)
        self.lifetime_points[(key, "after")] = frozenset(name for name, live in after_liveness.items() if live)

        killed_regions = (k for k, v in before_liveness.items() if before_liveness[k] and not after_liveness[k])
        removes = [InsertionPoint(stmt, RemoveRegionOp, reg) for reg in killed_regions]

        return removes

    # return the list of all node id's that keep this region alive
    def pointers(self, region):
        pointer_regions = {region, *self.graph.ancestors(region)}
        return [k for k,v in self.var_mapping.items() if v in pointer_regions]

    # a region is live if anything pointing to the region is live
    def is_live(self, region, live_tbl):
        return any(p in live_tbl and live_tbl[p] for p in self.pointers(region))

    def region_liveness(self, live_tbl):
        labels_by_region = {}
        for name, region in self.var_mapping.items():
            labels_by_region.setdefault(region, []).append(name)

        live_regions = set()
        for name, live in live_tbl.items():
            if not live or name not in self.var_mapping: continue
            region = self.var_mapping[name]
            live_regions.add(region)
            live_regions.update(self.graph.descendants(region))

        result = {}
        for region, labels in labels_by_region.items():
            result[self.preferred_name(labels)] = region in live_regions
        return result

    def preferred_name(self, labels):
        return min(labels, key=lambda label: (label not in self.param_names, label))

    def region_name(self, region):
        labels = [k for k, v in self.var_mapping.items() if v == region]
        if not labels: return None
        return self.preferred_name(labels)

    def region_names_for(self, names):
        regions = {self.var_mapping[name] for name in names if name in self.var_mapping}
        return {self.region_name(region) for region in regions}

    def ancestor_regions_by_distance(self, region, candidates):
        candidates = set(candidates)
        seen = {region}
        frontier = {region}
        result = []
        graph = self.graph._graph
        node_indices = self.graph._node_to_idx
        while frontier:
            indices = (index for node in frontier for index in graph.predecessor_indices(node_indices[node]))
            predecessors = {graph[index] for index in indices} - seen
            result.extend(sorted(predecessors & candidates))
            seen.update(predecessors)
            frontier = predecessors
        return result

    def has_live_source(self, reg_name, live_tbl):
        if reg_name not in self.var_mapping: return False
        region = self.var_mapping[reg_name]
        return any(self.is_live_source_path(name, live_tbl) for name, candidate in self.var_mapping.items() if candidate == region)

    def is_live_source_path(self, name, live_tbl):
        parts = name.split(".")
        if not live_tbl.get(parts[0], False): return False
        # A bookkeeping region handle cannot retrieve a field or a Coro input region.
        if len(parts) > 1 and parts[0] in self.context_handles: return False
        for i, part in enumerate(parts[1:], start=1):
            if part.isdigit(): return False
            if part.startswith("$") and i != len(parts) - 1: return False
        return True

    def transform_until_stable(self):
        if self.is_stable: return
        initial_param_names = self.param_names.copy()
        g, var_mapping = transform_until_stable(self.graph, self.var_mapping, self.param_names)
        self.graph = g
        self.var_mapping = var_mapping
        for source, target in self.region_merges: self.merge_regions(source, target)
        all_vars = set(self.var_mapping)
        final_param_names = set(initial_param_names) & all_vars
        self.param_names = final_param_names
        self.is_stable = True

    def merge_regions(self, source_name, target_name):
        source = self.var_mapping[source_name]
        target = self.var_mapping[target_name]
        if source == target: return

        merged = lambda region: target if region == source else region
        graph = nx.DiGraph()
        for region in self.graph._graph.nodes(): graph.add_node(merged(region))
        for source_index, target_index in self.graph._graph.edge_list():
            edge_source = merged(self.graph._graph[source_index])
            edge_target = merged(self.graph._graph[target_index])
            if edge_source != edge_target: graph.add_edge(edge_source, edge_target)
        self.graph = graph
        self.var_mapping = {name:merged(region) for name, region in self.var_mapping.items()}

    def as_constraints(self, names=None):
        if self.constraints.guards: return self.constraints.projected(self.constraints.names() if names is None else names)
        self.transform_until_stable()
        names_by_region = defaultdict(list)
        selected = self.var_mapping if names is None else {name:self.var_mapping[name] for name in names if name in self.var_mapping}
        for name, region in selected.items(): names_by_region[region].append(name)
        representatives = {region:self.preferred_name(names) for region, names in names_by_region.items()}
        result = Constraints(projections={name:root for name, root in self.projections.items() if name in selected})
        aliases = ((representatives[region], name) for region, names in names_by_region.items() for name in names)
        for representative, name in aliases: result.add((representative, "==", name))
        if names is not None:
            edges = ((source, target) for source in representatives for target in self.graph.descendants(source) & representatives.keys())
            for source, target in edges: result.add((representatives[source], "<", representatives[target]))
            return result
        for source_index, target_index in self.graph._graph.edge_list():
            source = self.graph._graph[source_index]
            target = self.graph._graph[target_index]
            result.add((representatives[source], "<", representatives[target]))
        return result

    def format(self):
        return pretty_print_graph(self.graph, self.var_mapping, self.param_names)

    def region_labels(self):
        labels = {}
        for name, node in self.var_mapping.items(): labels.setdefault(node, set()).add(name)
        return labels

    def projected_group(self, aliases):
        outputs = lambda name: name == "ret" or name.startswith("ret.")
        return any(name in self.projections for name in aliases) and all(name in self.projections or outputs(name) for name in aliases)

    def projected_contract(self, other):
        labels = other.region_labels()
        projections = {node for node, aliases in labels.items() if other.projected_group(aliases)}
        if not projections: return other
        old_names = {name for name in other.param_names if other.var_mapping.get(name) not in projections}
        args = (self.graph, self.var_mapping, other.graph, other.var_mapping, old_names, "body", "contract")
        if not check_graph_compatibility(*args)[0]: return other
        bounds = {node:other.graph.descendants(node) - projections for node in projections}
        facts = other.as_constraints()
        self.allow_projected_bindings(other, labels, bounds, facts)
        trial = PointsToGraph(facts, other.param_names)
        trial.transform_until_stable()
        old = {}
        for name, node in other.var_mapping.items():
            if node not in projections: old.setdefault(trial.var_mapping[name], set()).add(node)
        return other if any(len(nodes) > 1 for nodes in old.values()) else trial

    def allow_projected_bindings(self, other, labels, bounds, facts):
        common = other.var_mapping.keys() & self.var_mapping.keys()
        requests = []
        for name in common:
            node = other.var_mapping[name]
            if node not in bounds: continue
            actual = self.var_mapping[name]
            matches = (alias for alias in common if self.var_mapping[alias] == actual)
            aliases = [alias for alias in matches if other.var_mapping[alias] in bounds[node]]
            for alias in aliases: facts.add((name, "==", alias))
            requests.extend((name, actual, target) for target in bounds[node])
        for name, actual, target in requests:
            visible = labels[target] & self.var_mapping.keys()
            parents = {self.var_mapping[alias] for alias in visible}
            contains = any(actual == parent or actual in self.graph.descendants(parent) for parent in parents)
            if contains: facts.add((min(labels[target]), "<", name))

    def is_approximated_by(self, other, g1_name, g2_name):
        other = self.projected_contract(other)
        ok, comment = check_graph_compatibility(self.graph, self.var_mapping, other.graph, other.var_mapping, other.param_names, g1_name, g2_name)
        if ok: return ok, comment
        graphs = f"{g1_name}:\n{self.format()}\n\n{g2_name}:\n{other.format()}"
        return ok, f"{comment}\n\n{graphs}"

    def is_covered_by(self, other, g1_name, g2_name):
        self.transform_until_stable()
        other.transform_until_stable()
        return self.is_approximated_by(other, g1_name, g2_name)

@dataclass(frozen=True)
class RegionContract:
    graph: PointsToGraph
    names: tuple[str, ...]

@dataclass
class CallableRegions:
    param_names: list
    entry_names: list
    output_names: tuple | list
    annotated_facts: Constraints
    live_at_return: dict
    override_check: object = None
    runtime_entry_names: list | None = None
    behavior_graph: PointsToGraph | None = None
    behavior_names: tuple | list = ()
    annotated_graph_name: str = "points-to graph specified by signature and annotations"

@dataclass
class Captures:
    roots: set[str] = field(default_factory=set)
    local: set[str] = field(default_factory=set)
    inputs: dict[str, set[str]] = field(default_factory=dict)
    borrowed: set[str] = field(default_factory=set)

    def add(self, root, inputs=(), local=True):
        self.roots.add(root)
        self.inputs.setdefault(root, set()).update(inputs)
        if local: self.local.add(root)

    def update(self, other):
        for root in other.roots: self.add(root, other.inputs[root], root in other.local)
        self.borrowed.update(other.borrowed)

    def retain(self, found, facts, names):
        graph = PointsToGraph(facts, set(names))
        graph.transform_until_stable()
        inputs = {name for root in self.roots - self.local for name in self.inputs.get(root, ())}
        roots = {graph.var_mapping[name] for name in inputs if name in graph.var_mapping}
        reachable = {region for root in roots for region in (root, *graph.graph.descendants(root))}
        incoming = {graph.var_mapping[name] for name in names if name in graph.var_mapping}
        self.borrowed.update(name for name, region in graph.var_mapping.items() if region in reachable - incoming)
        added = found._set - facts._set
        retained = {fact for fact in added if fact[0] in self.local or fact[0] not in self.roots}
        return facts.union(Constraints(retained))

def region_contract_accepts(facts, param_names, contracts):
    if not contracts: return True
    graph = PointsToGraph(facts, set(param_names))
    graph.transform_until_stable()
    for contract in contracts:
        found = (graph.graph, graph.var_mapping)
        specified = (contract.graph.graph, contract.graph.var_mapping)
        graph_names = ("runtime-coalesced points-to graph", "points-to graph specified by signature and annotations")
        ok, _comment = check_graph_compatibility(*found, *specified, contract.names, *graph_names)
        if not ok: return False
    return True

def coalesce_output_regions(facts, boundary_names, live_roots, param_names, info, contracts=()):
    boundary_names = tuple(dict.fromkeys(normalize_constraint_name(name) for name in boundary_names))
    live_roots = tuple(dict.fromkeys(normalize_constraint_name(name) for name in live_roots))
    result = facts.copy()
    for name in (*boundary_names, *live_roots): result.add((name, "==", name))
    if contracts:
        # Semantic contracts were checked before placement. Coalescing must preserve those validated relationships.
        baseline = PointsToGraph(result, set(param_names))
        baseline.transform_until_stable()
        contracts = tuple(RegionContract(baseline, contract.names) for contract in contracts)

    while True:
        graph = PointsToGraph(result, set(param_names))
        graph.transform_until_stable()
        boundary_regions = {graph.var_mapping[name] for name in boundary_names if name in graph.var_mapping}
        live_region_roots = (graph.var_mapping[name] for name in live_roots if name in graph.var_mapping)
        live_regions = {region for root in live_region_roots for region in (root, *graph.graph.descendants(root))}
        hidden_regions = live_regions - boundary_regions
        if not hidden_regions: return result

        ordered_regions = graph.graph.topological_sort()
        hidden_region = next(region for region in ordered_regions if region in hidden_regions)
        candidates = graph.ancestor_regions_by_distance(hidden_region, boundary_regions)
        hidden_name = graph.region_name(hidden_region)
        if not candidates:
            raise Exception(f"{info}: Escaping region {hidden_name} is not reachable from a caller-visible region.")

        boundary_order = {name:i for i, name in enumerate(boundary_names)}
        candidate_names = []
        for candidate in candidates:
            names = [name for name in boundary_names if graph.var_mapping.get(name) == candidate]
            candidate_names.extend(sorted(names, key=boundary_order.get))

        hidden_names = [name for name, region in graph.var_mapping.items() if region == hidden_region]
        candidate_order = {name:i for i, name in enumerate(candidate_names)}
        possessors = {name for name in candidate_names if any(hidden.startswith(f"{name}.") for hidden in hidden_names)}
        possessors = sorted(possessors, key=lambda name: (-name.count("."), candidate_order[name]))
        candidate_names = [*possessors, *(name for name in candidate_names if name not in possessors)]

        accepted = None
        for candidate_name in candidate_names:
            trial = result.copy()
            trial.merge_regions(hidden_name, candidate_name)
            if not region_contract_accepts(trial, param_names, contracts): continue
            accepted = trial
            break
        if accepted is not None:
            result = accepted
            continue
        message = f"{info}: Escaping region {hidden_name} cannot be coalesced with a caller-visible region"
        message += " without violating the callable's region contract."
        raise Exception(message)

def local_callback_regions(owner, graph, env):
    if env is None: return set()
    callbacks = {param.name for param in owner.params if isinstance(param.type(env), Function)} & graph.param_names
    if not callbacks: return set()
    # A code pointer cannot acquire a reference to new storage. A result, handler,
    # or other incoming owner that can reach the group still controls its lifetime.
    anchors = {graph.var_mapping[name] for name in graph.param_names - callbacks}
    nodes = {graph.var_mapping[name] for name in callbacks} - anchors
    candidates = {graph.region_name(node) for node in nodes if anchors.isdisjoint(graph.graph.ancestors(node))}
    if not candidates: return set()
    managed = {point.reg_name for points in owner.insertion_points.values() for point in points if point.op == CreateRegionOp}
    return candidates - managed

def record_lifetime_results(owner, body, graph, live_at_return, borrowed=(), env=None):
    graph.transform_until_stable()
    live_tbl = {k:False for k,v in graph.var_mapping.items()} | live_at_return
    insertion_points = {}
    variable_liveness_at_start = body.liveness(live_tbl, graph, insertion_points)
    liveness_at_start = graph.region_liveness(variable_liveness_at_start)
    is_live = liveness_at_start.get
    created_regions = graph.created_region_names
    for key, points in insertion_points.items():
        dead_points = [point for point in points if not is_live(point.reg_name, False)]
        insertion_points[key] = [point for point in dead_points if point.op != RemoveRegionOp or point.reg_name in created_regions]
    insertion_points = {stmt_id:points for stmt_id, points in insertion_points.items() if points}
    if graph.compactions:
        creations = {point.reg_name:point for points in insertion_points.values() for point in points if point.op == CreateRegionOp}
        for statement in graph.compactions.values(): statement.place(graph, creations)
    owner.insertion_points = insertion_points
    owner.local_callback_regions = local_callback_regions(owner, graph, env)
    owner.region_mapping = {k:graph.region_name(v) for k,v in graph.var_mapping.items()}
    owner.liveness_at_start = liveness_at_start
    owner.borrowed_regions = {owner.region_mapping[name] for name in borrowed if name in owner.region_mapping}

def captured_region_facts(body, facts, names, captures):
    if not captures.roots: return facts
    original = facts
    while True:
        graph = PointsToGraph(facts, names)
        graph.transform_until_stable()
        graph.captures = captures.roots
        # Entry regions are kept alive for removal planning, but captures retain actual uses only.
        body.liveness({}, graph, {})
        combined = facts.union(graph.capture_facts)
        if combined._set == facts._set: return captures.retain(combined, original, names)
        facts = combined

def check_callable_lifetime_constraints(definition, body_scope, regions):
    behavior_graph = regions.behavior_graph
    found_facts = body_scope.points_to_facts
    result = "self" if definition.name == "init" else "ret"
    result_type = body_scope.cls.type() if result == "self" else definition._return_type
    result_layout = RegionResult.for_method if body_scope.behavior else RegionResult.for_type
    layout = result_layout(body_scope.type_env, result_type)
    runtime_outputs = tuple(regions.output_names)
    if result == "ret": runtime_outputs = tuple(dict.fromkeys((*runtime_outputs, *layout.names(body_scope.type_env, result))))
    extra_outputs = set(runtime_outputs) - set(regions.output_names)
    if extra_outputs:
        found_facts = preserve_output_destinations(found_facts, regions.annotated_facts, regions.param_names, runtime_outputs)
    capture_inputs = found_facts.union(regions.annotated_facts)
    captures = captured_region_facts(definition.body, capture_inputs, regions.param_names, body_scope.captures)
    found_facts = found_facts.union(Constraints(captures._set - capture_inputs._set))
    for required_name in body_scope.required_region_names:
        regions.annotated_facts.add((required_name, "==", required_name))

    annotated_graph = PointsToGraph(regions.annotated_facts, regions.param_names)
    discovered_graph = PointsToGraph(found_facts, regions.param_names)

    if regions.override_check: regions.override_check(annotated_graph)

    discovered_graph.transform_until_stable()
    annotated_graph.transform_until_stable()

    discovered_graph_name = "discovered points-to graph of function body"
    annotated_graph_name = regions.annotated_graph_name
    ok, comment = discovered_graph.is_approximated_by(annotated_graph, discovered_graph_name, annotated_graph_name)
    if not ok: raise Exception(f"{definition.info}: {comment}")

    parameters = found_facts.parameters | regions.annotated_facts.parameters
    if behavior_graph: parameters |= behavior_graph.constraints.parameters
    for values in value_cases(parameters):
        if not values: continue
        if any(not body_scope.type_env.value_type_possible(parameter) for parameter in values): continue
        found = PointsToGraph(found_facts.evaluated(values), regions.param_names)
        declared = PointsToGraph(regions.annotated_facts.evaluated(values), regions.param_names)
        ok, comment = found.is_covered_by(declared, discovered_graph_name, annotated_graph_name)
        if not ok:
            names = ", ".join(sorted(str(parameter) for parameter in values))
            raise Exception(f"{definition.info}: With reference-free {names}: {comment}")
        if regions.override_check: regions.override_check(declared, values)
        if not behavior_graph: continue
        behavior = PointsToGraph(behavior_graph.constraints.evaluated(values), regions.param_names)
        ok, comment = found.is_covered_by(behavior, discovered_graph_name, "dispatch contract")
        if not ok: raise Exception(f"{definition.info}: {comment}")

    if behavior_graph:
        behavior_discovered_graph = PointsToGraph(found_facts, set(regions.behavior_names))
        behavior_discovered_graph.transform_until_stable()
        behavior_graph.transform_until_stable()
        behavior_graph_name = "points-to graph specified by the dynamically dispatched behavior"
        ok, comment = behavior_discovered_graph.is_approximated_by(behavior_graph, discovered_graph_name, behavior_graph_name)
        if not ok: raise Exception(f"{definition.info}: {comment}")

    runtime_entry_names = regions.entry_names if regions.runtime_entry_names is None else regions.runtime_entry_names
    runtime_param_names = {*regions.param_names, *runtime_entry_names, *regions.behavior_names, *runtime_outputs}
    contracts = [RegionContract(annotated_graph, tuple((*regions.output_names, *regions.entry_names)))]
    if behavior_graph: contracts.append(RegionContract(behavior_graph, tuple(regions.behavior_names)))
    boundary_names = (*runtime_outputs, *runtime_entry_names)
    live_roots = (root for root, live in regions.live_at_return.items() if live)
    runtime_facts = found_facts.union(regions.annotated_facts)
    runtime_facts = coalesce_output_regions(runtime_facts, boundary_names, live_roots, runtime_param_names, definition.info, contracts)
    runtime_graph = PointsToGraph(runtime_facts, runtime_param_names)
    borrowed = body_scope.captures.borrowed
    record_lifetime_results(definition, definition.body, runtime_graph, regions.live_at_return, borrowed, body_scope.type_env)
    added = [name for name in runtime_outputs if name in extra_outputs]
    definition.output_region_slots = (*definition.output_region_slots, *added)
    record_region_signature(definition, body_scope, runtime_outputs, found_facts.union(regions.annotated_facts), layout)

def preserve_output_destinations(facts, annotations, param_names, outputs):
    strong = facts.union(annotations)
    strong.region_merges = ()
    for name in outputs: strong.add((name, "==", name))
    graph = PointsToGraph(strong, {*param_names, *outputs})
    graph.transform_until_stable()
    protected = {graph.var_mapping[name] for name in outputs}
    result = facts.copy()
    result.region_merges = tuple((a, b) for a, b in facts.region_merges if graph.var_mapping.get(a) not in protected)
    return result

def record_region_signature(definition, scope, outputs, facts, layout=None):
    signature = make_region_signature(definition, scope, outputs, definition.output_region_slots, facts, layout)
    definition.region_signature = signature
    definition.output_region_slots = (*definition.output_region_slots, *signature.inputs)

def make_region_signature(definition, scope, outputs, slots, facts, layout=None):
    roots = {param.name:param.type(scope.type_env) for param in (*definition.params, *definition.uses)}
    if scope.cls and ("self" in scope.type_table or definition.name == "init"): roots["self"] = scope.cls.type()
    roots["ret"] = scope.type_env.simplify(definition.return_type())
    strong = facts.copy()
    strong.region_merges = ()
    for name in outputs: strong.add((name, "==", name))
    graph = PointsToGraph(strong, {*roots, *outputs})
    graph.transform_until_stable()
    entries = {f"arg${i}":(param.name, param.type(scope.type_env)) for i, param in enumerate(definition.params)}
    if "self" in roots and definition.name != "init": entries["self"] = ("self", roots["self"])
    destinations = {graph.var_mapping[name] for name in slots}
    paths = input_paths(scope.type_env, entries)
    inputs = {name:path for name, path in paths.items() if graph.var_mapping.get(name) not in destinations}
    result = "self" if definition.name == "init" else "ret"
    layout = layout or RegionResult.for_type(scope.type_env, roots[result])
    return RegionSignature(scope.type_env, roots, tuple(outputs), graph, inputs, entries, result, layout)

def function_entry_region_names(function, body_scope):
    type_env = body_scope.type_env
    region_params = [param for param in function.params if not is_value_type(param.type(type_env))]
    names = [name for param in region_params for name in type_region_param_names(body_scope, param.name, param.type(type_env))]
    handlers = body_scope.handlers.values()
    names.extend(name for handler in handlers for name in type_region_param_names(body_scope, handler.root, handler.typ))
    if body_scope.cont_root: names.append(body_scope.cont_root)
    return names

def function_annotated_facts(function, body_scope, param_names, annotations=None):
    annotated_facts = function.constraints_for(body_scope, annotations)

    for param in function.params:
        param_type = param.type(body_scope.type_env)
        param_constraints = body_scope.type_env.constraints_of(param_type).map({"self":param.name})
        annotated_facts = annotated_facts.union(param_constraints)

    if function.return_type():
        return_constraints = body_scope.type_env.constraints_of(function.return_type()).map({"self":"ret"})
        annotated_facts = annotated_facts.union(return_constraints)

    for name in param_names: annotated_facts.add((name, "==", name))
    root_types = {param.name:param.type(body_scope.type_env) for param in function.params}
    for handler in body_scope.handlers.values():
        facts = body_scope.type_env.constraints_of(handler.typ).map({"self":handler.root})
        annotated_facts = annotated_facts.union(facts)
        root_types[handler.root] = handler.typ
    uses = {param.name:param.type(body_scope.type_env) for param in function.uses}
    annotated_facts = annotated_facts.union(body_scope.type_env.handler_effects(uses))
    if uses: root_types["cont"] = Coro()
    if function.return_type(): root_types["ret"] = function.return_type()
    return expand_alias_groups(body_scope, annotated_facts, root_types)

def check_function_lifetime_constraints(function, body_scope):
    return_type = function.return_type()
    if return_type: return_type = body_scope.simplify(return_type)
    entry_names = function_entry_region_names(function, body_scope)
    output_layout = body_scope.type_env.region_layout("ret", return_type)
    function.output_region_slots = (*output_layout.slots, "cont") if function.uses else output_layout.slots
    param_names = [*entry_names, *output_layout.names]
    annotated_facts = function_annotated_facts(function, body_scope, param_names)
    live_at_return = {param.name:True for param in function.params if not is_value_type(param.type(body_scope.type_env))}
    live_at_return.update({handler.root:True for handler in body_scope.handlers.values() if not is_value_type(handler.typ)})
    captures = body_scope.type_env.can_capture(handler.typ for handler in body_scope.handlers.values())
    if captures or "cont" in function.constraints.roots(): live_at_return["cont"] = True
    if return_type and not is_value_type(return_type): live_at_return["ret"] = True
    regions = CallableRegions(param_names, entry_names, output_layout.names, annotated_facts, live_at_return)
    check_callable_lifetime_constraints(function, body_scope, regions)
    contract = lambda annotations: function_annotated_facts(function, body_scope, param_names, annotations)
    warn_region_annotations(function, body_scope, contract)


def same_region_contract(left, right):
    if left.projections != right.projections or left.region_merges != right.region_merges: return False
    names = left.names() | right.names()
    for values in value_cases(left.parameters | right.parameters):
        graphs = []
        for facts in (left, right):
            facts = facts.evaluated(values)
            for name in names: facts.add((name, "==", name))
            graphs.append(PointsToGraph(facts, names).as_constraints(names)._set)
        if graphs[0] != graphs[1]: return False
    return True


def annotation_groups(facts, references):
    groups = (frozenset(root for root in group if root.split(".")[0] in references) for group in facts.alias_groups)
    return {group for group in groups if group}


def warn_region_annotations(definition, scope, contract):
    annotations = definition._constraints.annotations
    unit = scope.comp_unit
    if not annotations or definition.info.filepath != unit.source: return
    if definition.info.id in unit.annotation_checks: return
    unit.annotation_checks.add(definition.info.id)
    params = (param for param in definition.params if not is_value_type(param.type(scope.type_env)))
    references = {normalize_constraint_name(param.name).split(".")[0] for param in params}
    result = definition.return_type()
    reference_result = result is not None and not is_value_type(scope.simplify(result))
    if reference_result: references.add("ret")
    if "self" in scope.type_table and not is_value_type(scope.type_table["self"]): references.add("self")
    if scope.cls and definition.name == "init": references.add("self")
    original = definition.constraints_for(scope, definition._constraints)
    groups = annotation_groups(original, references)
    baseline = contract(definition._constraints)
    remaining = list(range(len(annotations)))
    # Keep equality rather than replacing it with a pair of opposing holds relations.
    for index in sorted(remaining, key=lambda index: annotations[index].equality):
        trial = Constraints().union(*(annotations[i].facts for i in remaining if i != index))
        effective = definition.constraints_for(scope, trial)
        if annotation_groups(effective, references) != groups: continue
        # no_alias also controls projection of generic reference returns at call sites.
        if reference_result and effective.no_alias != original.no_alias: continue
        if not same_region_contract(baseline, contract(trial)): continue
        remaining.remove(index)
        annotation = annotations[index]
        message = f"Redundant region annotation `{annotation.text}`; implied by the remaining contract and defaults."
        warn_explicit(message, RegionWarning, str(definition.info.filepath), annotation.line or definition.info.line_number)

class CompilationUnit:
    dependency_graph: nx.DiGraph
    export_dependency_graph: nx.DiGraph
    codegenned: set
    toplevel_ops: list
    main: Path
    processed_imports: set
    repository: object | None

    def __init__(self):
        self.dependency_graph = nx.DiGraph()
        self.required = set()
        self.export_dependency_graph = nx.DiGraph()
        self.codegenned = set()
        self.toplevel_ops = []
        self.main = None
        self.processed_imports = set()
        self.repository = None
        self.borrowing = False
        self.source = None
        self.annotation_checks = set()
        self.constructions = {}
        self.constructor_classes = {}

    def ensure_not_self_import(self, import_info, target_path: Path):
        if not import_info:
            return
        if import_info.filepath != target_path:
            return
        raise Exception(f"{import_info}: A file should never import itself")

    def require(self, site, path):
        if site and site.filepath != self.source: return
        if path and path != self.source: self.required.add(logical_module_path(path))

    def record_import_dependencies(self, import_info, target_paths, target, export_dependency=True):
        if not import_info:
            return
        for path in target_paths:
            self.dependency_graph.add_edge(import_info.filepath, path)
            if export_dependency: self.export_dependency_graph.add_edge(import_info.filepath, path)
        if not export_dependency: return
        self.ensure_acyclic_imports(import_info, target)

    def ensure_acyclic_imports(self, import_info, target):
        dependency_cycle = next(self.export_dependency_graph.simple_cycles(), None)
        if dependency_cycle:
            graph = f"Dependency graph:\n{self.export_dependency_graph.repr()}"
            raise Exception(f"{import_info}: Import of {target} from {import_info.filepath} creates a cycle in the dependency graph.\n\n{graph}")

@dataclass(frozen=True)
class ScopedName:
    root: str
    outside: object


@dataclass
class ScopeExit:
    block: Block
    last_op: Operation
    insert_before: bool
    types_snapshot: dict
    symbols_snapshot: dict
    may_rewind: bool
    cleanup: list[Operation]

    def __init__(self, scope, may_rewind):
        self.block = scope.region.last_block
        self.last_op = scope.region.last_block.last_op
        self.types_snapshot = scope.type_table.copy()
        self.symbols_snapshot = scope.symbol_table.copy()
        self.may_rewind = may_rewind
        self.insert_before = False
        self.cleanup = []

    def insert_ops(self, ops):
        if not self.last_op:
            if len(self.block.ops) != 0:
                raise Exception("Should never happen")
            self.block.add_ops(ops)
            return
        if self.insert_before:
            self.block.insert_ops_before(ops, self.last_op)
            return
        self.block.insert_ops_after(ops, self.last_op)

    def restore(self, name, scope):
        tables = ((self.types_snapshot, scope.type_table), (self.symbols_snapshot, scope.symbol_table))
        for snapshot, outer in tables:
            if name in outer: snapshot[name] = outer[name]
            else: snapshot.pop(name, None)

@dataclass(frozen=True)
class RegionCell:
    pointer: SSAValue
    # Transient storage can die before its region: discard its address after reading, and never clear it.
    transient: bool = False
    cleanup: SSAValue | None = None
    # A materialized owner is non-null; ordinary source-region caches can contain null.
    handle: SSAValue | None = field(default=None, compare=False)

    def read(self, materialize=True):
        if materialize: return MaterializeRegionOp.make(self.pointer)
        return llvm.LoadOp(self.pointer, llvm.LLVMPointerType.opaque())

    def clear(self):
        if self.transient: return []
        null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
        targets = [self.pointer] if self.cleanup is None else [self.pointer, self.cleanup]
        return [null, *[llvm.StoreOp(null.results[0], target) for target in targets]]

    def destination(self):
        return llvm.GEPOp(self.pointer, [1], pointee_type=RegionStorage.pointer)

    def copy_to(self, target):
        return [MemCpyOp.make(self.pointer, target, RegionStorage.cell)]

    def addresses(self):
        yield self.pointer
        if self.cleanup is not None: yield self.cleanup

class TrackedCell(RegionCell):
    def destination(self):
        return llvm.GEPOp(self.pointer, [2], pointee_type=RegionStorage.pointer)

    def addresses(self):
        yield self.pointer

    def copy_to(self, target):
        # A longer-lived copy must not retain this cell's private stack bookkeeping.
        source_boundary = self.destination()
        target_boundary = llvm.GEPOp(target, [1], pointee_type=RegionStorage.pointer)
        handle = llvm.LoadOp(self.pointer, RegionStorage.pointer)
        boundary = llvm.LoadOp(source_boundary.results[0], RegionStorage.pointer)
        stores = [llvm.StoreOp(handle.results[0], target), llvm.StoreOp(boundary.results[0], target_boundary.results[0])]
        return [source_boundary, target_boundary, handle, boundary, *stores]

@dataclass(frozen=True)
class Handler:
    typ: TypeAttribute
    root: str
    continuation: str = "cont"
    captures: set[str] = field(default_factory=set, compare=False)

    def outer(self):
        return self

    def binding_type(self):
        return self.typ

    def can_capture(self, type_env):
        typ = type_env.simplify(self.typ)
        bound = type_env.bound(typ)
        choices = bound.types.data if isinstance(bound, Union) else (bound,)
        return type_env.can_capture(choices)

    def parents(self):
        return iter(())

    def bind_regions(self, scope, views, context, name):
        typ = scope.simplify(self.binding_type())
        if isinstance(typ, TypeParameter): typ = scope.type_env.bound(typ)
        interfaces = {scope.simplify(view) for view in views}
        interfaces = {scope.type_env.bound(view) for view in interfaces}
        if not interfaces: return
        # An opaque callee may copy this binding into a job. Its copied parents share the job's region.
        for parent, view in product(self.parents(), interfaces):
            effects = scope.type_env.handler_effects({name:view}, {name:parent.binding_type()})
            facts = effects.map({name:parent.root, "cont":context})
            scope.points_to_facts = scope.points_to_facts.union(facts)
        graph = PointsToGraph(scope.points_to_facts, set())
        graph.transform_until_stable()
        owner = graph.var_mapping[normalize_constraint_name(self.root)]
        captured = graph.var_mapping[context]
        if owner != captured and captured not in graph.graph.descendants(owner): return
        cls = scope.get_class(None, typ)
        handlers = scope.passed_handlers(scope.handlers, name)
        facts = cls.continuation_constraints(scope.type_env, typ, interfaces, handlers)
        mapping = {name:handler.root for name, handler in handlers.items()} | {"self":self.root, "cont":context}
        # Recover storage and forwarding relationships hidden by the callee's handler interface.
        scope.points_to_facts = scope.points_to_facts.union(facts.map(mapping))


@dataclass(frozen=True)
class LocalHandler(Handler):
    value_type: TypeAttribute = field(kw_only=True)
    parent: Handler | None = None
    views: set[TypeAttribute] = field(default_factory=set, compare=False)
    rooted: bool = False

    def outer(self):
        return self.parent

    def binding_type(self):
        return self.value_type

    def parents(self):
        if self.parent is None: return
        yield self.parent
        yield from self.parent.parents()

class Scope:
    parent: "Scope"
    cls: "Class"
    method: "Method"
    behavior: "Behavior"
    wile: "WhileStatement"
    region: Region
    comp_unit: CompilationUnit
    type_env: TypeEnvironment
    points_to_facts: Constraints
    symbol_table: dict
    type_table: dict
    required_region_names: set
    parameterization_cache: dict
    exits: list
    returns: list[ScopeExit]
    insertion_points: dict
    region_mapping: dict
    created_regions: dict
    region_cells: dict
    removed_regions: set
    dead_sources: set[str]
    output_region_slots: dict

    def __init__(self, parent=None, cls=None, behavior=None, method=None, wile=None):
        self.region = Region([Block([])])

        self.comp_unit = parent.comp_unit if parent else CompilationUnit()
        self.type_env = TypeEnvironment(parent.type_env) if parent else TypeEnvironment()
        self.type_env.comp_unit = self.comp_unit
        self.points_to_facts = parent.points_to_facts.copy() if parent else Constraints()

        self.symbol_table = parent.symbol_table.copy() if parent else {}
        self.type_table = parent.type_table.copy() if parent else {}
        self.required_region_names = parent.required_region_names.copy() if parent else set()
        self.created_regions = parent.created_regions.copy() if parent else {}
        self.region_cells = parent.region_cells.copy() if parent else {}
        self.removed_regions = parent.removed_regions.copy() if parent else set()
        self.dead_sources = parent.dead_sources.copy() if parent else set()
        self.output_region_slots = parent.output_region_slots.copy() if parent else {}
        self.region_signature = parent.region_signature if parent and not method else None
        self.region_slot_names = parent.region_slot_names if parent and not method else ()
        self.region_continuation = parent.region_continuation if parent and not method else "cont"
        self.region_values = parent.region_values.copy() if parent and not method else {}
        self.region_inputs = parent.region_inputs if parent and not method else None
        self.uninitialized_regions = parent.uninitialized_regions.copy() if parent else set()
        self.handlers = parent.handlers.copy() if parent and not method else {}
        self.handler_bindings = parent.handler_bindings.copy() if parent and not method else {}
        self.handler_data = parent.handler_data.copy() if parent and not method else {}
        self.handler_scope = parent.handler_scope if parent and not method else None
        self.resources = parent.resources.copy() if parent and not method else set()
        self.resource_slots = parent.resource_slots.copy() if parent and not method else {}
        self.tail_resumes = parent.tail_resumes.copy() if parent and not method else {}
        self.shadows = parent.shadows.copy() if parent and not method else {}
        self.cont_root = parent.cont_root if parent and not method else None
        self.captures = parent.captures if parent and not method else Captures()
        self.borrowed_regions = parent.borrowed_regions if parent and not method else set()
        self.borrow_specs = parent.borrow_specs.copy() if parent and not method else {}
        self.insertion_points = parent.insertion_points.copy() if parent else {}
        self.region_mapping = parent.region_mapping.copy() if parent else {}
        self.parameterization_cache = parent.parameterization_cache.copy() if parent and parent.method else {}
        self.type_context = parent.type_context if parent and not method else None
        self.type_captures = parent.type_captures if parent and not method else {}
        self.cls = parent.cls if (parent and parent.cls and not cls) else cls
        self.method = parent.method if (parent and parent.method and not method) else method
        self.behavior = parent.behavior if (parent and parent.behavior and not behavior) else behavior
        self.wile = parent.wile if (parent and parent.wile and not wile and not method) else wile
        self.exits = parent.exits if (parent and parent.wile and not wile and not method) else []
        self.returns = parent.returns if parent and not method else []
        
        self.parent = parent
        self.constructions = parent.constructions if parent else None

    def restore_locals(self, types, symbols, shadowed=()):
        for current, previous in ((self.type_table, types), (self.symbol_table, symbols)):
            locals = {name for name in current.keys() - previous.keys() if not name.startswith("@")}
            for name in locals: current.pop(name)
            for name in shadowed: current.pop(name, None)
            current.update({name:previous[name] for name in shadowed if name in previous})

    def local_root(self, name):
        binding = self.shadows.get(name)
        return binding.root if binding else name

    def shadow_scope(self, name):
        binding = self.shadows.get(name)
        return binding.outside if binding else None

    def handler_scopes(self):
        current = self
        while current and current.handler_scope:
            while current.parent and current.parent.handler_scope is current.handler_scope: current = current.parent
            yield current
            current = current.parent

    def require_loop(self, info, jump):
        if self.wile: return
        if any(body.parent.wile for body in self.handler_scopes()):
            raise NotImplementedError(f"{info}: {jump.capitalize()} out of a resumable handler scope is not implemented yet.")
        raise Exception(f"{info}: Can't {jump} when not in loop")

    def require_return(self, info):
        for body in self.handler_scopes():
            handlers = (body.handlers[name] for name in body.handler_scope.names)
            if not any(handler.can_capture(body.type_env) for handler in handlers): continue
            raise NotImplementedError(f"{info}: Returning out of a resumable handler scope is not implemented yet.")

    def handler_initial(self, names):
        calls = [llvm.CallOp("EffectInitial", self.handler_binding(name), return_type=IntegerType(1)) for name in names]
        operations = [calls[0]]
        for call in calls[1:]:
            combined = llvm.AndOp(operations[-1].results[0], call.results[0])
            operations.extend([call, combined])
        return operations

    def commit_local(self, name):
        if not self.handler_scope or name not in self.handler_scope.assignments: return
        # A resumed body changes its own bindings, never those of an enclosing execution.
        block = self.region.last_block
        for body in self.handler_scopes():
            handler = body.handler_scope
            if handler is self.shadow_scope(name): break
            if name not in handler.assignments: break
            parent = body.parent
            initial_ops = body.handler_initial(handler.names)
            initial = initial_ops[-1].results[0]
            typ = parent.type_table[name]
            value = self.cast(self.symbol_table[name], self.type_table[name], typ)
            assign = AssignOp.make(parent.symbol_table[name], value.results[0], typ)
            write = Block([value, assign])
            branch = IfOp.create(operands=[initial], regions=[Region(write)])
            block.add_ops([*initial_ops, branch])
            block = write

    def receive_handlers(self, uses):
        self.handlers = {param.name:Handler(param.type(self.type_env), param.name) for param in uses}
        self.handler_bindings = {}
        self.handler_data = {}
        if uses: self.cont_root = "cont"
        for param in uses:
            if param.name in self.type_table: raise Exception(f"{param.info}: Handler {param.name} conflicts with a parameter.")
            param.typeflow(self)

    def require_handlers(self, info, uses, context=""):
        for name, expected in uses.items():
            handler = self.handlers.get(name)
            if handler is None: raise Exception(f"{info}: Required handler {name} is not available{context}.")
            if self.subtype(handler.typ, expected): continue
            raise Exception(f"{info}: Handler {name} has type {handler.typ}; {expected} is required{context}.")

    def passed_handlers(self, uses, invoked=None):
        handlers = {name:self.handlers[name].outer() if name == invoked else self.handlers[name] for name in uses}
        return {name:handler for name, handler in handlers.items() if handler is not None}

    def call_continuation(self, info, uses, invoked=None):
        names = [name for name, typ in uses.items() if self.type_env.can_capture((typ,))]
        handlers = self.passed_handlers(names, invoked)
        for name, handler in handlers.items():
            if not isinstance(handler, LocalHandler): continue
            typ = self.simplify(uses[name])
            handler.views.add(self.type_env.bound(typ))
        handlers = list(handlers.values())
        roots = tuple(dict.fromkeys(handler.continuation for handler in handlers))
        root = roots[0] if roots else self.cont_root or info.id + "_cont"
        for other in roots[1:]: self.points_to_facts.merge_regions(other, root)
        for handler in handlers: handler.captures.add(root)
        local = any(isinstance(handler, LocalHandler) and not handler.rooted for handler in handlers)
        if handlers: self.captures.add(root, local=local)
        self.points_to_facts.add((root, "==", root))
        return root

    def capture_inputs(self, root, names, uses, invoked=None):
        if not root or root not in self.captures.roots: return
        handlers = self.passed_handlers(uses, invoked)
        inputs = {*names, *(handler.root for handler in handlers.values())}
        self.captures.inputs.setdefault(root, set()).update(inputs)
        effects = self.type_env.handler_effects({name:uses[name] for name in handlers})
        mapping = {name:handler.root for name, handler in handlers.items()} | {"cont":root}
        self.points_to_facts = self.points_to_facts.union(effects.map(mapping))

    def handler_binding(self, name):
        if name in self.handler_bindings: return self.handler_bindings[name]
        index = llvm.ConstantOp(IntegerAttr.from_int_and_width(tuple(self.handlers).index(name), 32), IntegerType(32))
        binding = llvm.CallOp("EffectBinding", index.results[0], return_type=llvm.LLVMPointerType.opaque())
        self.region.last_block.add_ops([index, binding])
        self.handler_bindings[name] = binding.results[0]
        return binding.results[0]

    def handler_value(self, name):
        if name in self.symbol_table: return self.symbol_table[name]
        binding = self.handler_binding(name)
        address = llvm.CallOp("EffectValue", binding, return_type=llvm.LLVMPointerType.opaque())
        typ = self.handlers[name].typ
        loaded = llvm.LoadOp(address.results[0], typ.base_typ())
        loaded.attributes["handler_value"] = UnitAttr()
        wrapped = WrapOp.make(loaded.results[0], typ)
        cast = self.cast(wrapped.results[0], typ, typ)
        self.region.last_block.add_ops([address, loaded, wrapped, cast])
        self.symbol_table[name] = cast.results[0]
        return cast.results[0]

    def handler_reference(self, name):
        value = self.handler_value(name)
        typ = self.handlers[name].typ
        if name in self.handler_data or is_value_type(typ): return value
        # Passing a binding through uses need not expose it; reading its value does.
        shared = EffectFenceOp.make(value, typ, publish=True)
        self.region.last_block.add_op(shared)
        self.handler_data[name] = shared.results[0]
        return value

    def make_handler_frame(self, names, replacements=None):
        replacements = replacements or {}
        bindings = [replacements[name] if name in replacements else self.handler_binding(name) for name in names]
        pointer = llvm.LLVMPointerType.opaque()
        schema = llvm.LLVMArrayType.from_size_and_type(len(bindings), pointer)
        frame = AllocateOp.make(schema) if bindings else llvm.ZeroOp.create(result_types=[pointer])
        scope_ops = [frame]
        for i, binding in enumerate(bindings):
            index = llvm.ConstantOp(IntegerAttr.from_int_and_width(i, 32), IntegerType(32))
            scope_ops.extend([index, llvm.CallOp("InitEffectSlot", frame.results[0], index.results[0], binding)])
        self.region.last_block.add_ops(scope_ops)
        return frame.results[0]

    def set_handler_frame(self, names, replacements=None):
        frame = self.make_handler_frame(names, replacements)
        previous = llvm.CallOp("SetEffectFrame", frame, return_type=llvm.LLVMPointerType.opaque())
        self.region.last_block.add_op(previous)
        return previous.results[0]

    def effect_fence(self, value, typ, stable=False):
        if not isinstance(typ, FatPtr): return EffectFenceOp.make(value, typ)
        cls = self.get_class(None, typ)
        empty = StringAttr(cls.symbol_name()) if not cls.fields_types() else None
        return EffectFenceOp.make(value, typ, empty, stable)

    def adopt_compilation_unit(self, comp_unit):
        self.comp_unit = comp_unit
        self.type_env.comp_unit = comp_unit

    def set_region_plan(self, definition):
        self.region_mapping = definition.region_mapping
        self.insertion_points = definition.insertion_points
        self.borrowed_regions = definition.borrowed_regions
        self.region_signature = definition.region_signature

    def set_live_regions(self, liveness):
        self.created_regions = {name:None for name, live in liveness.items() if live}

    def region_aliases(self, reg_name):
        canonical = self.region_mapping.get(reg_name, reg_name)
        return {reg_name, canonical, *(name for name, mapped in self.region_mapping.items() if mapped == canonical)}

    def bind_region(self, name, handle=None, cell=None, transient=False, cleanup=None):
        names = self.region_aliases(name)
        self.created_regions.update(dict.fromkeys(names, handle))
        if cell is not None: self.region_cells.update(dict.fromkeys(names, RegionCell(cell, transient, cleanup)))

    def bind_materialized(self, name, handle):
        self.bind_region(name, handle)
        cell = self.region_cell(name)
        if cell is None: return
        cell = replace(cell, handle=handle)
        self.region_cells.update(dict.fromkeys(self.region_aliases(name), cell))

    def cast(self, operand, from_typ, to_typ, region=None):
        bound = self.type_env.bound(from_typ) if isinstance(from_typ, TypeParameter) else None
        if isinstance(bound, Union) and isinstance(to_typ, Union):
            # A cast can be prepared before its branch exists; emit its setup only when lowering the cast.
            setup = Scope(self)
            operands = [operand, setup.get_parameterization(from_typ)]
            unpack = BoundUnionOp.create(operands=operands, attributes={"typ":bound.base_typ()}, result_types=[bound])
            setup.region.last_block.add_op(unpack)
            cast = CastOp.make(operand, from_typ, to_typ, region)
            cast.add_region(setup.region)
            return cast
        if region is None and needs_box_region(from_typ, to_typ):
            output = next((name for name, index in self.output_region_slots.items() if index == 0), None)
            if output is not None: region = self.allocation_region(output)
        cast = CastOp.make(operand, from_typ, to_typ, region)
        if bound is not None: cast.attributes["source_bound"] = bound
        return cast

    def insert_region_creations(self, stmt):
        # No user call occurs within this batch, so its borrowing snapshots are identical.
        guard = None
        for point in self.region_points(stmt, CreateRegionOp):
            canonical = self.region_mapping.get(point.reg_name, point.reg_name)
            borrowed = canonical in self.borrowed_regions
            if borrowed and guard is None: guard = self.borrow_spec()
            create = self.create_region_cell if point.deferred else self.create_region
            handle = create(point.reg_name, guard=guard if borrowed else None)
            if point.movable: self.region.last_block.add_op(llvm.CallOp("EnableCompaction", handle))

    def insert_region_removals(self, stmt):
        # A region handle can be stored in another region removed at this point.
        removals = []
        for point in self.region_points(stmt, RemoveRegionOp):
            operand = self.region_operand(point.reg_name, False)
            if operand: removals.append((point, operand))
        for point, operand in removals:
            canonical = self.region_mapping.get(point.reg_name, point.reg_name)
            self.region.last_block.add_op(self.region_removal(point.reg_name, operand))
            cell = self.region_cell(canonical) or self.region_cell(point.reg_name)
            if cell: self.region.last_block.add_ops(cell.clear())
            names = self.region_aliases(point.reg_name)
            aliases = dict.fromkeys(names)
            self.created_regions.update(aliases)
            self.region_cells.update(aliases)
            self.removed_regions.update(names)
            self.dead_sources.update(names)

    def region_removal(self, name, operand):
        canonical = self.region_mapping.get(name, name)
        if canonical not in self.borrowed_regions: return RemoveRegionOp.make(name, operand)
        cell = self.region_cells.get(canonical) or self.region_cells.get(name)
        if cell and cell.cleanup is not None:
            saved = llvm.LoadOp(cell.cleanup, RegionStorage.pointer)
            self.region.last_block.add_op(saved)
            operand = saved.results[0]
        spec = self.borrow_specs.get(canonical)
        callee = "RemoveBorrowedRegion" if spec is not None else "TryRemoveRegion"
        arguments = [operand, spec] if spec is not None else [operand]
        return llvm.CallOp(callee, *arguments)

    def region_points(self, stmt, op_type):
        key = insertion_key(stmt)
        if key not in self.insertion_points: return ()
        return (point for point in self.insertion_points[key] if point.op == op_type)

    def create_region(self, reg_name, guard=None):
        canonical = self.region_mapping.get(reg_name, reg_name)
        names = self.region_aliases(reg_name)
        existing = self.created_regions.get(canonical) or self.created_regions.get(reg_name)
        if existing:
            self.created_regions.update(dict.fromkeys(names, existing))
            self.removed_regions.difference_update(names)
            return existing
        cell = None
        if canonical in self.borrowed_regions:
            spec = guard or self.borrow_spec()
            cell = self.create_region_cell()
            cleanup = AllocateOp.make(RegionStorage.pointer)
            null = llvm.ZeroOp.create(result_types=[RegionStorage.pointer])
            clear = llvm.StoreOp(null.results[0], cleanup.results[0])
            self.region.last_block.add_ops([cleanup, null, clear])
            self.borrow_specs[canonical] = spec
            self.bind_region(reg_name, cell=cell, cleanup=cleanup.results[0])
            destination = self.region_cells[canonical].destination()
            bucket = llvm.LoadOp(destination.results[0], RegionStorage.pointer)
            self.region.last_block.add_ops([destination, bucket])
            op = llvm.CallOp("CreateTrackedRegion", bucket.results[0], cleanup.results[0], return_type=RegionStorage.pointer)
        else:
            op = CreateRegionOp.make(reg_name)
        self.region.last_block.add_op(op)
        if cell is not None: self.region.last_block.add_op(llvm.StoreOp(op.results[0], cell))
        self.created_regions[reg_name] = op.results[0]
        self.created_regions[canonical] = op.results[0]
        for name, mapped in self.region_mapping.items():
            if mapped == canonical and name in self.created_regions: self.created_regions[name] = op.results[0]
        self.removed_regions.difference_update(names)
        return op.results[0]

    def create_region_cell(self, reg_name=None, handle=None, unused=False, guard=None):
        canonical = self.region_mapping.get(reg_name, reg_name)
        # Deferred storage must preserve a region already created in the enclosing scope.
        if reg_name is not None and handle is None and not unused:
            existing = self.region_cell(reg_name)
            if existing and not existing.transient: return existing.pointer
            handle = self.created_regions.get(canonical) or self.created_regions.get(reg_name)
        tracked = not unused and reg_name is not None and handle is None and canonical in self.borrowed_regions
        cell = AllocateOp.make(RegionStorage.tracked_cell if tracked else RegionStorage.cell)
        if unused:
            zero = llvm.ZeroOp.create(result_types=[RegionStorage.cell])
            self.region.last_block.add_ops([cell, zero, llvm.StoreOp(zero.results[0], cell.results[0])])
            return cell.results[0]
        null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
        init = llvm.CallOp("InitRegionCell", cell.results[0], handle or null.results[0])
        self.region.last_block.add_ops([cell, null, init])
        if reg_name is None: return cell.results[0]
        cleanup = None
        if tracked:
            spec = guard or self.borrow_spec()
            self.borrow_specs[canonical] = spec
            track = llvm.CallOp("TrackRegionCell", cell.results[0], spec, return_type=RegionStorage.pointer)
            self.region.last_block.add_op(track)
            cleanup = track.results[0]
        # A path through a nil field seeds the cell with null. A later
        # allocation must materialize that cell, even if the call never did.
        aliases = self.region_aliases(reg_name)
        if handle is not None and any(self.nullable_region_path(alias) for alias in aliases): handle = None
        self.bind_region(reg_name, handle, cell.results[0], cleanup=cleanup)
        if tracked:
            storage = TrackedCell(cell.results[0], cleanup=cleanup)
            self.region_cells.update(dict.fromkeys(aliases, storage))
        self.removed_regions.difference_update(aliases)
        return cell.results[0]

    def borrow_spec(self):
        names = [name for name, handler in self.handlers.items() if self.type_env.can_capture((handler.typ,))]
        bindings = [self.handler_binding(name) for name in names]
        array_type = llvm.LLVMArrayType.from_size_and_type(len(bindings), RegionStorage.pointer)
        array = AllocateOp.make(array_type)
        spec = AllocateOp.make(RegionStorage.guard)
        block = self.region.last_block
        block.add_ops([array, spec])
        for index, binding in enumerate(bindings):
            slot = llvm.ConstantOp(IntegerAttr.from_int_and_width(index, 32), IntegerType(32))
            block.add_ops([slot, llvm.CallOp("InitEffectSlot", array.results[0], slot.results[0], binding)])
        count = llvm.ConstantOp(IntegerAttr.from_int_and_width(len(bindings), 64), IntegerType(64))
        init = llvm.CallOp("InitBorrowSpec", spec.results[0], array.results[0], count.results[0])
        block.add_ops([count, init])
        return spec.results[0]

    def output_region_frame_operand(self, info, name):
        canonical = self.region_mapping.get(name, name)
        # This destination came from the caller, even when it aliases an input.
        if name == self.region_continuation and name in self.output_region_slots:
            return self.region_cell(name).pointer
        handle = self.existing_region(name)
        if handle is not None: return self.create_region_cell(handle=handle)
        self.allocation_region(name, required=False)
        cell = self.region_cell(canonical) or self.region_cell(name)
        if cell and cell.handle is not None: return self.create_region_cell(handle=cell.handle)
        if cell: return cell.pointer
        handle = self.region_operand(canonical) or self.region_operand(name)
        if not handle and self.region_signature and name in self.region_signature.graph.projections:
            handle = self.source_region((name.split(".")[0],))
            if handle is not None: return self.create_region_cell(handle=handle)
        if not handle: raise Exception(f"{info}: Could not find output region handle for {name}.")
        return self.create_region_cell(name, handle)



    def projection_value(self, path):
        root, *parts = path.split(".")
        source, typ = self.symbol_table[root], self.type_table[root]
        for part in parts:
            cls = self.get_class(None, typ)
            field = next(f for f in cls.fields() if f.declaration.name == "@" + part)
            actual = self.specialize([cls.type()], [typ], field.type())
            source = self.read_region_field(source, cls, field, actual)
            typ = actual
        return source



    def stored_region_handle(self, paths):
        for path in paths:
            handle = self.region_from_source(path, concrete=True)
            if handle is not None: return handle
        emitter = RegionEmitter(self)
        handle = emitter.null()
        for path in reversed(paths):
            candidate = self.region_from_source(path)
            if candidate is None: continue
            bits = emitter.emit(llvm.PtrToIntOp(candidate))
            missing = emitter.emit(arith.Cmpi(bits, emitter.integer(0), "eq"))
            handle = emitter.emit(arith.Select(missing, handle, candidate))
        return handle

    def projection_groups(self, typ, paths):
        facts = self.type_env.constraints_of(typ).map({"self":"value"})
        for path in paths: facts.add((path, "==", path))
        graph = PointsToGraph(facts, set(paths))
        graph.transform_until_stable()
        groups = {}
        for i, path in enumerate(paths): groups.setdefault(graph.var_mapping[path], []).append(i)
        return groups.values()

    def set_output_region_frame(self, info, region_names, needs_regions=True, continuation=None, unused=None, call=None):
        return RegionEmitter(self).set_frame(info, region_names, continuation, unused, call)

    def restore_output_region_frame(self, frame):
        if not frame: return
        self.region.last_block.add_op(RestoreOutputRegionFrameOp.make(frame.previous))

    def receive_output_regions(self, region_names, continuation="cont"):
        local_names = self.method.definition.local_callback_regions if self.method else ()
        self.region_inputs = RegionInputs(self.region.last_block, local_names)
        self.region_cells = {}
        self.removed_regions = set()
        self.dead_sources = set()
        slots = {}
        for index, name in enumerate(region_names):
            slots.update(dict.fromkeys(self.region_aliases(name), index))
        self.output_region_slots = slots
        self.region_slot_names = tuple(region_names)
        self.region_continuation = continuation

    def codegen_body(self, body):
        body.codegen(self)
        self.region_inputs.release_locals(self.region.last_block)

    def region_cell(self, reg_name):
        canonical = self.region_mapping.get(reg_name, reg_name)
        cell = self.region_cells.get(canonical) or self.region_cells.get(reg_name)
        if cell: return cell
        slot = self.output_region_slots.get(canonical)
        if slot is None: slot = self.output_region_slots.get(reg_name)
        if slot is None: return None
        name = self.region_slot_names[slot]
        emitter = RegionEmitter(self)
        parts = self.region_signature.path_parts(name) if self.region_signature else name.split(".")[1:]
        path = tuple(parts)
        if name == self.region_continuation: pointer = emitter.operation(RegionContinuationOp)
        elif self.region_signature is None: pointer = self.region_inputs.output_cell(self, slot)
        elif self.region_signature and name in self.region_signature.inputs:
            handle = self.input_region_handle(name)
            fallback = self.create_region_cell(handle=handle)
            group = self.region_inputs.get(self, path[:1])
            typ = self.region_signature.entries[path[0][1:]][1]
            offset = emitter.width(RegionShape.of(self.type_env, typ).before(path[1:]))
            pointer = emitter.operation(RegionInputCellOp, group, offset, fallback)
        else: pointer = self.region_inputs.cell(self, path)
        names = {name for name, index in self.output_region_slots.items() if index == slot}
        cell = RegionCell(pointer)
        self.region_cells.update(dict.fromkeys(names, cell))
        return cell

    def input_region_handle(self, name):
        handle = self.existing_region(name)
        if handle is not None: return handle
        graph = self.region_signature.graph
        node = graph.var_mapping[name]
        bounds = graph.graph.descendants(node)
        names = [alias for alias, target in graph.var_mapping.items() if target in bounds and not alias.startswith(name + ".")]
        handle = self.source_region(names)
        if handle is None: handle = self.region_from_source(name, cached=False)
        if handle is None: raise Exception(f"Cannot retrieve backing region for input {name}.")
        return handle

    def evaluate(self, expression):
        value = expression.codegen(self)
        if value is not None:
            self.region_values[expression.info.id] = (value, expression.exprtype(self))
            self.define_source(expression.info.id)
        return value

    def define_source(self, *names):
        roots = tuple(normalize_constraint_name(name) for name in names)
        self.dead_sources = {name for name in self.dead_sources if not any(name == root or name.startswith(root + ".") for root in roots)}

    def existing_region(self, name):
        if self.region_signature is None: return None
        mapping = self.region_signature.graph.var_mapping
        if name not in mapping: return None
        aliases = (key for key, node in mapping.items() if node == mapping[name])
        return self.source_region(aliases)

    def source_region(self, aliases):
        for _, alias in sorted((-name.count("."), name) for name in aliases):
            parts = alias.split(".")
            if parts[0] in self.uninitialized_regions: continue
            saved = self.created_regions.copy()
            handle = self.region_from_source(alias, concrete=True, cached=False)
            self.created_regions = saved
            if handle is not None: return handle
        return None

    def region_operand(self, reg_name, materialize=True):
        reg_name = self.region_mapping.get(reg_name, reg_name)
        if reg_name in self.removed_regions: return None
        if reg_name in self.created_regions:
            region = self.created_regions[reg_name]
            if region: return region
        cell = self.region_cell(reg_name)
        if cell:
            op = cell.read(materialize)
            self.region.last_block.add_op(op)
            names = {reg_name, *(name for name, region_cell in self.region_cells.items() if region_cell == cell)}
            if materialize: self.created_regions.update(dict.fromkeys(names, op.results[0]))
            if cell.transient: self.region_cells.update(dict.fromkeys(names))
            return op.results[0]
        region = self.equivalent_region_operand(reg_name)
        if region:
            self.created_regions[reg_name] = region
            return region
        region = self.region_from_source(reg_name)
        if not region:
            if not materialize or not self.region_inputs or reg_name not in self.region_inputs.local_names: return None
            # Only the invocation owns this cell. Outgoing frames receive the
            # handle in their own cells, so replacing one cannot change cleanup.
            cell = self.region_inputs.local_cell(self, reg_name)
            op = MaterializeRegionOp.make(cell)
            self.region.last_block.add_op(op)
            return op.results[0]
        self.created_regions[reg_name] = region
        return region

    def equivalent_region_operand(self, reg_name):
        aliases = [name for name, mapped in self.region_mapping.items() if mapped == reg_name and name != reg_name]
        for name in [reg_name, *aliases]:
            region = self.region_from_source(name, concrete=True)
            if not region: continue
            self.created_regions[name] = region
            return region
        for name in aliases:
            if name in self.created_regions and self.created_regions[name]: return self.created_regions[name]
            region = self.region_from_source(name)
            if not region: continue
            self.created_regions[name] = region
            return region
        return None

    def virtual_region_source(self, reg_name, source, source_type, part):
        cls = self.get_class(None, source_type)
        region = cls.virtual_region(part)
        if not region: return None
        offset = IntegerAttr.from_int_and_width(region.offset, IntegerType(64))
        vtable_bytes = IntegerAttr.from_int_and_width(cls.vtable_size() * 8, 32)
        attrs = {"offset":offset, "vtable_bytes":vtable_bytes, "region_name":StringAttr(part)}
        op = GetRegionOp.create(operands=[source], attributes=attrs, result_types=[llvm.LLVMPointerType.opaque()])
        self.region.last_block.add_op(op)
        self.created_regions[reg_name] = op.results[0]
        return op.results[0]

    def codegen_init(self):
        return self.method and self.method.definition.name == "init"

    def direct_self_field_ready(self, index, field):
        if not self.codegen_init() or index != 1: return True
        return field.declaration.name in self.type_table

    def direct_self_region_ready(self, index, source_type, part):
        if not self.codegen_init() or index != 1: return True
        cls = self.get_class(None, source_type)
        region = cls.virtual_region(part)
        if not region: return True
        binding = region.binding_path()
        if not binding: return True
        parts = normalize_constraint_name(binding).split(".")
        if len(parts) < 2 or parts[0] != "self": return True
        if parts[1].startswith("$"): return True
        return "@" + parts[1] in self.type_table

    def region_from_source(self, reg_name, concrete=False, cached=True):
        if cached and reg_name in self.created_regions and self.created_regions[reg_name]:
            return self.created_regions[reg_name]
        parts = reg_name.split(".")
        # The allocation exists before init, but its fields cannot supply allocation destinations yet.
        if len(parts) > 1 and parts[0] in self.uninitialized_regions: return None
        # Recreating a region does not revive the objects that occupied its previous lifetime.
        if any(".".join(parts[:i]) in self.dead_sources for i in range(1, len(parts) + 1)): return None
        if parts[0] in self.region_values:
            source, typ = self.region_values[parts[0]]
            return self.region_from_value(reg_name, source, self.simplify(typ), parts, concrete)
        if parts[0] in self.handlers:
            source = self.handler_value(parts[0])
            return self.region_from_value(reg_name, source, self.handlers[parts[0]].typ, parts, concrete)
        if parts[0] not in self.symbol_table or parts[0] not in self.type_table: return None

        source = self.symbol_table[parts[0]]
        source_type = self.simplify(self.type_table[parts[0]])

        return self.region_from_value(reg_name, source, source_type, parts, concrete)

    def coroutine_region_from_value(self, reg_name, source, source_type, part, is_final):
        if not is_final: return None
        index_text = part.removeprefix("$ret")
        if not index_text.isdigit(): return None
        index = int(index_text)
        layout = self.type_env.coroutine_layout(source_type)
        if index >= layout.output_count: return None
        # Coroutine output slots share a handle, even before the first resume.
        slot = CoroutineRegionSlotOp.make(source, 0, layout.typ)
        materialize = MaterializeRegionOp.make(slot.results[0])
        self.region.last_block.add_ops([slot, materialize])
        self.bind_region(reg_name, materialize.results[0])
        return materialize.results[0]

    def coro_input_region_from_value(self, reg_name, source, source_type, parts):
        if get_nested_type_parameters(source_type.input_type): return None
        name = ".".join(parts)
        layout = self.type_env.region_layout("coro.$input", source_type.input_type)
        facts = self.type_env.constraints_of(source_type).map({"self":"coro"})
        graph = PointsToGraph(facts, set())
        graph.transform_until_stable()
        target = graph.var_mapping.get(f"coro.{name}")
        index = next((j for j, slot in enumerate(layout.slots) if graph.var_mapping[slot] == target), None)
        if index is None: return None
        op = CoroInputRegionOp.make(source, index)
        self.region.last_block.add_op(op)
        self.created_regions[reg_name] = op.results[0]
        return op.results[0]

    def region_from_value(self, reg_name, source, source_type, parts, concrete=False):
        root = parts[0]
        # Erased and nullable values may have no region; an equivalent storage handle is preferable.
        if concrete and isinstance(source_type, (TypeParameter, Union)): return None
        if concrete and is_named_fatptr(source_type, "Object"): return None

        for i, part in enumerate(parts[1:], start=1):
            if isinstance(source_type, Union) and concrete: return None
            if isinstance(source_type, Union): return self.nullable_region(reg_name, source, source_type, parts, i)
            coro_input = isinstance(source_type, Coro) and part == "$input"
            if coro_input: return self.coro_input_region_from_value(reg_name, source, source_type, parts[i:])
            is_coroutine_region = isinstance(source_type, Coroutine) and part.startswith("$ret")
            if is_coroutine_region: return self.coroutine_region_from_value(reg_name, source, source_type, part, i == len(parts) - 1)
            if not isinstance(source_type, FatPtr): return None
            if part.startswith("$") and i != len(parts) - 1: return None
            if part.startswith("$") and root == "self" and not self.direct_self_region_ready(i, source_type, part): return None
            if part.startswith("$"): return self.virtual_region_source(reg_name, source, source_type, part)

            cls = self.get_class(None, source_type)
            field = next((field for field in cls.fields() if field.declaration.name == "@" + part), None)
            if not field: return None
            if root == "self" and not self.direct_self_field_ready(i, field): return None

            field_type = self.specialize([cls.type()], [source_type], field.type())
            if is_value_type(field_type): return None
            if concrete and isinstance(field_type, (TypeParameter, Union)): return None
            if concrete and is_named_fatptr(field_type, "Object"): return None

            source = self.read_region_field(source, cls, field, field_type)
            source_type = field_type

        union_members = source_type.types.data if isinstance(source_type, Union) else ()
        buffers = [member for member in union_members if isinstance(member, Buffer)]
        if len(union_members) == 2 and Nil() in union_members and buffers:
            return self.nullable_region(reg_name, source, source_type, parts, len(parts))
        fat_ptr_union = any(isinstance(member, (FatPtr, TypeParameter, Coro)) for member in union_members)
        fat_ptr_union = fat_ptr_union and all(isinstance(member, (FatPtr, TypeParameter, Coro, Nil)) for member in union_members)
        if isinstance(source_type, (FatPtr, TypeParameter, Coro)) or fat_ptr_union:
            op = RegionOfOp.make(source)
        elif isinstance(source_type, Buffer):
            op = RegionOfBufferOp.make(source)
        elif isinstance(source_type, Coroutine):
            op = RegionOfCoroutineOp.make(source)
        else:
            return None
        self.region.last_block.add_op(op)
        self.created_regions[reg_name] = op.results[0]
        return op.results[0]

    def read_region_field(self, source, cls, field, field_type):
        original = field.declaration.type(self.type_env)
        attrs = {"offset":IntegerAttr(field.offset, 64), "vtable_bytes":IntegerAttr(cls.vtable_size() * 8, 32),
                 "original_type":original.base_typ()}
        if isinstance(original, FatPtr): attrs["assumed_type"] = original.symbol()
        get = GetFieldOp.create(operands=[source], attributes=attrs, result_types=[original])
        self.region.last_block.add_op(get)
        if not isinstance(original, TypeParameter): return get.results[0]
        cast = CastOp.make(get.results[0], original, field_type)
        self.region.last_block.add_op(cast)
        return cast.results[0]

    def nullable_region(self, name, source, typ, parts, index):
        members = [member for member in typ.types.data if member != Nil()]
        if Nil() not in typ.types.data or len(members) != 1 or not isinstance(members[0], (FatPtr, Buffer)): return None
        present = Scope(self)
        cast = present.cast(source, typ, members[0])
        present.region.last_block.add_op(cast)
        remaining = [".".join(parts[:index]), *parts[index:]]
        handle = present.region_from_value(name, cast.results[0], members[0], remaining)
        if handle is None: return None
        slot = AllocateOp.make(RegionStorage.pointer)
        null = llvm.ZeroOp.create(result_types=[RegionStorage.pointer])
        check = CheckFlagOp.present(source)
        condition = UnwrapOp.create(operands=[check.results[0]], result_types=[IntegerType(1)])
        present.region.last_block.add_op(llvm.StoreOp(handle, slot.results[0]))
        branch = IfOp.create(operands=[condition.results[0]], regions=[present.region])
        result = llvm.LoadOp(slot.results[0], RegionStorage.pointer)
        ops = [slot, null, llvm.StoreOp(null.results[0], slot.results[0]), check, condition, branch, result]
        self.region.last_block.add_ops(ops)
        return result.results[0]

    def nullable_region_path(self, name):
        parts = name.split(".")
        handler = self.handlers.get(parts[0])
        value = self.region_values.get(parts[0])
        if value is None and handler is None and parts[0] not in self.symbol_table: return None
        typ = handler.typ if handler else self.type_table.get(parts[0])
        if value is not None: typ = value[1]
        if typ is None: return None
        for index, part in enumerate(parts[1:], start=1):
            typ = self.simplify(typ)
            if isinstance(typ, Union) and Nil() in typ.types.data: return ".".join(parts[:index])
            if not isinstance(typ, FatPtr) or part.startswith("$"): return None
            cls = self.get_class(None, typ)
            field = next((field for field in cls.fields() if field.declaration.name == "@" + part), None)
            if field is None: return None
            typ = self.specialize([cls.type()], [typ], field.type())
        return None

    def conditional_region(self, name):
        if not self.method: return None
        canonical = self.region_mapping.get(name, name)
        # Constructor output cells provision new fields, rather than naming existing input regions.
        if self.codegen_init() and canonical in self.output_region_slots: return None
        roots = {"self", *self.handlers, *(param.name for param in self.method.definition.params)}
        aliases = sorted(alias for alias in self.region_aliases(name) if alias.split(".")[0] in roots)
        paths = (self.nullable_region_path(alias) for alias in aliases)
        return next((path for path in paths if path is not None), None)

    def allocation_region(self, name, required=True):
        nullable = self.conditional_region(name)
        if nullable is None: return None
        aliases = sorted(self.region_aliases(name))
        direct = (alias for alias in aliases if not self.nullable_region_path(alias))
        concrete = (self.region_from_source(alias, concrete=True, cached=False) for alias in direct)
        stored = (self.stored_field_region(alias) for alias in aliases)
        handle = next((value for value in chain(concrete, stored) if value is not None), None)
        if handle is not None:
            cell = self.region_cell(name)
            if cell: self.region.last_block.add_op(llvm.StoreOp(handle, cell.pointer))
            if cell: self.region_cells.update(dict.fromkeys(aliases, replace(cell, handle=None)))
            self.created_regions.update(dict.fromkeys(aliases, handle))
            return handle
        if not required: return None
        location = f"{self.method.definition.info}: " if self.method else ""
        raise Exception(f"{location}Cannot allocate into region {name}: {nullable} may be nil. Check for a non-nil value first.")

    def stored_field_region(self, name):
        parts = name.split(".")
        if len(parts) != 2 or parts[0] != "self" or not self.cls: return None
        field = next((field for field in self.cls.fields() if field.declaration.name == "@" + parts[1]), None)
        if field is None or not nullable_fatptr(field.type()): return None
        if not self.direct_self_field_ready(1, field): return None
        # Field stores preserve the root destination on nil; child destinations still require an object.
        return self.region_from_source(name, cached=False)

    def check_output_regions(self, info, names, facts, types):
        conditional = [name for name in names if self.conditional_region(name)]
        if not conditional: return
        expanded = expand_call_constraints(self.type_env, facts, types, tuple(types))
        inputs = {root:typ for root, typ in types.items() if root != info.id and root not in names and not is_value_type(typ)}
        entries = {name for root, typ in inputs.items() for name in type_region_param_names(self, root, typ)}
        for name in (*names, *entries): expanded.add((name, "==", name))
        graph = PointsToGraph(expanded, entries)
        graph.transform_until_stable()
        existing = {graph.var_mapping[name] for name in entries}
        for name in conditional:
            if graph.var_mapping[name] not in existing: self.allocation_region(name)

    def region_for_expr(self, expr_id):
        existing = self.existing_region(expr_id)
        if existing is not None: return existing
        if expr_id not in self.region_mapping: return None
        reg_name = self.region_mapping[expr_id]
        checked = self.allocation_region(reg_name)
        if checked is not None: return checked
        region = self.region_operand(reg_name)
        if region: return region
        if not self.codegen_init() or not self.cls: return None

        names = self.region_aliases(reg_name)
        for name in names:
            parts = name.split(".")
            if len(parts) < 2 or parts[0] != "self" or parts[1].startswith("$"): continue
            field_name = "@" + parts[1]
            if field_name in self.type_table: continue
            field = next((field for field in self.cls.fields() if field.declaration.name == field_name), None)
            if not field or is_value_type(field.type()): continue
            region = self.create_region(reg_name)
            for name in names: self.created_regions[name] = region
            return region

        for virtual_region in self.cls.virtual_region_entries():
            suffix = f"self.{self.cls.region_suffix(virtual_region.name)}"
            binding = virtual_region.binding_path()
            if not binding: continue
            binding = normalize_constraint_name(binding)
            if suffix not in names and binding not in names: continue
            parts = binding.split(".")
            if len(parts) < 2 or parts[0] != "self" or parts[1].startswith("$"): continue
            if "@" + parts[1] in self.type_table: continue
            region = self.create_region(reg_name)
            for name in names: self.created_regions[name] = region
            return region
        return None

    @property
    def classes(self):
        return self.type_env.classes

    @property
    def functions(self):
        return self.type_env.functions

    def get_class(self, node_info, typ):
        return self.type_env.get_class(node_info, typ)

    def get_function(self, node_info, fn_name, path=None):
        return self.type_env.get_function(node_info, fn_name, path)

    def visible_fatptr(self, node_info, name, type_params=None):
        return self.type_env.visible_fatptr(node_info, name, type_params)

    def add_class(self, cls):
        return self.type_env.add_class(cls)

    def add_function(self, fn):
        return self.type_env.add_function(fn)

    def add_surface(self, surface, hidden=()):
        hidden = set(hidden)
        for cls in surface.class_values():
            if cls.name in hidden or logical_module_path(cls.info.filepath) in self.classes.get(cls.name, ()): continue
            self.add_class(cls)
        for item in surface.function_entries():
            name = item.name()
            if name in hidden or item.path in self.functions.get(name, ()): continue
            self.type_env.add_function(item.definition, name)
        for name, path, meaning in surface.alias_entries():
            if name in hidden or path in self.type_env.declared_aliases.get(name, ()): continue
            self.type_env.add_declared_alias(name, path, meaning)

    def subtype(self, left, right):
        return self.type_env.subtype(left, right)

    def convertible(self, left, right):
        return self.type_env.convertible(left, right)

    def matches(self, left, right):
        return self.type_env.matches(left, right)

    def simplify(self, typ):
        return self.type_env.simplify(typ)

    def ancestors(self, typ):
        return self.type_env.ancestors(typ)

    def specialize(self, formal_types, concrete_types, target_type):
        return self.type_env.specialize(formal_types, concrete_types, target_type)

    def merge_ops(self, other: "Scope"):
        other_first_block = other.region.first_block
        self_last_block = self.region.last_block
        other.region.move_blocks(self.region)
        ops_to_move = [*other_first_block.ops]
        for op in ops_to_move:
            self_last_block.add_op(other_first_block.detach_op(op))
        self.region.detach_block(other_first_block)
        other_first_block.erase()
        other.region.erase()

    def offset_to(self, from_typ, to_typ):
        primitive = self.type_env.primitive_class(from_typ)
        if primitive is not None and to_typ != Any(): return primitive.offset_to(to_typ)
        if from_typ in builtin_types.values() or to_typ in builtin_types.values(): return 0
        if isinstance(from_typ, FatPtr) and isinstance(to_typ, FatPtr): return self.get_class(None, from_typ).offset_to(to_typ)
        raise Exception(f"not implemented yet for types {from_typ} and {to_typ}")

    def get_parameterization(self, typ):
        if isinstance(typ, (TypeParameter, SelfType)) and self.type_context is not None:
            index = self.type_captures.setdefault(typ, len(self.type_captures))
            slot = llvm.GEPOp(self.type_context, [index], pointee_type=llvm.LLVMPointerType.opaque())
            value = llvm.LoadOp(slot.results[0], llvm.LLVMPointerType.opaque())
            self.region.last_block.add_ops([slot, value])
            return value.results[0]
        if isinstance(typ, SelfType):
            if "called_type" in self.symbol_table: return self.symbol_table["called_type"]
            return describe_self(self, typ.upper())
        self_types = self.cls.type_parameters if "self" in self.symbol_table else []
        scoped_types = self.method.param_types() if "local_parameterizations" in self.symbol_table.keys() else []
        t_name_hierarchy = name_hierarchy(typ)
        nested_type_parameters = get_nested_type_parameters(typ)
        statically_known = not nested_type_parameters

        if statically_known:
            t_id_hierarchy = id_hierarchy(typ, [])
            counts = region_counts(self.type_env, typ, ())
            parameterization = ParameterizationOp.make([], t_id_hierarchy, t_name_hierarchy, counts)
            self.region.last_block.add_op(parameterization)
            self.parameterization_cache[typ] = parameterization.results[0]
            return parameterization.results[0]

        if typ in self_types:
            ambient_type_field = next(field for field in self.cls.stored_type_fields() if field.declaration.type_param == typ)
            offset = IntegerAttr.from_int_and_width(ambient_type_field.offset, IntegerType(64))
            local_self = [self.symbol_table["self"]]
            attr_dict = {"offset":offset, "vtable_bytes":IntegerAttr.from_int_and_width(self.cls.vtable_size() * 8, 32)}
            field_acc = GetTypeFieldOp.create(operands=local_self, attributes=attr_dict, result_types=[ReifiedType()])
            self.region.last_block.add_op(field_acc)
            self.parameterization_cache[typ] = field_acc.results[0]
            return field_acc.results[0]

        if self.cls and typ in self.cls.type_parameters and "class_parameterizations" in self.symbol_table:
            return self.parameterization_at(self.symbol_table["class_parameterizations"], self.cls.type_parameters.index(typ))

        if isinstance(typ, TypeParameter) and any(typ in get_nested_type_parameters(param_t) for param_t in scoped_types):
            scoped_parameterizations_array = self.symbol_table["local_parameterizations"]
            i, first_arg_with_type = next((i, param_t) for (i, param_t) in enumerate(scoped_types) if typ in get_nested_type_parameters(param_t))
            if not isinstance(first_arg_with_type, FatPtr):
                indices = ArrayAttr([IntegerAttr.from_int_and_width(idx, 32) for idx in type_index(first_arg_with_type, typ)])
                gep = llvm.GEPOp(scoped_parameterizations_array, [i], pointee_type=llvm.LLVMPointerType.opaque())
                load = llvm.LoadOp(gep.results[0], llvm.LLVMPointerType.opaque())
                parameterization = ParameterizationIndexationOp.create(operands=[load.results[0]], attributes={"indices":indices}, result_types=[llvm.LLVMPointerType.opaque()])
                self.region.last_block.add_ops([gep, load, parameterization])
                self.parameterization_cache[typ] = parameterization.results[0]
                return parameterization.results[0]
            t_cls = self.get_class(None, first_arg_with_type)
            if len(type_index(first_arg_with_type, typ)) < 1:
                print(first_arg_with_type)
                print(typ)
                print(type_index(first_arg_with_type, typ))
                raise Exception()
            corresponding_formal_tp = t_cls.type_parameters[type_index(first_arg_with_type, typ)[0]]
            t_field = t_cls.type_field_of(corresponding_formal_tp)
            offset = IntegerAttr.from_int_and_width(t_field.offset, IntegerType(64))
            method_scope = self.method_def_scope()
            wrapped = WrapOp.make(method_scope.region.block.args[len(method_scope.region.block.args) - len(self.method.param_types()) + i])
            attr_dict = {"offset":offset, "vtable_bytes":IntegerAttr.from_int_and_width(self.cls.vtable_size() * 8, 32)}
            field_acc = GetTypeFieldOp.create(operands=[wrapped.results[0]], attributes=attr_dict, result_types=[ReifiedType()])
            self.region.last_block.add_ops([wrapped, field_acc])
            if len(type_index(first_arg_with_type, typ)) < 2: return field_acc.results[0]
            indices = ArrayAttr([IntegerAttr.from_int_and_width(idx, 32) for idx in type_index(first_arg_with_type, typ)][1:])
            parameterization = ParameterizationIndexationOp.create(operands=[field_acc.results[0]], attributes={"indices":indices}, result_types=[llvm.LLVMPointerType.opaque()])
            self.region.last_block.add_op(parameterization)
            self.parameterization_cache[typ] = parameterization.results[0]
            return parameterization.results[0]

        if isinstance(typ, TypeParameter):
            if self.method and typ in self.method.result_parameters(): return self.result_parameterization(typ)
            raise Exception(f"Could not retrieve parameterization for {typ}; available parameter types: {scoped_types}.")
        
        # the type involves a type parameter but is not itself a type paramete
        # we need to get the locations and parameterizations of the type parameters involved
        t_id_hierarchy = id_hierarchy(typ, nested_type_parameters)
        nested_parameterizations = [self.get_parameterization(t) for t in nested_type_parameters]
        counts = region_counts(self.type_env, typ, nested_type_parameters)
        parameterization = ParameterizationOp.make(nested_parameterizations, t_id_hierarchy, t_name_hierarchy, counts)
        self.region.last_block.add_op(parameterization)
        self.parameterization_cache[typ] = parameterization.results[0]
        return parameterization.results[0]

    def result_parameterization(self, typ):
        index = len(self.method.param_types()) + self.method.result_parameters().index(typ)
        return self.parameterization_at(self.symbol_table["local_parameterizations"], index)

    def parameterization_at(self, table, index):
        slot = llvm.GEPOp(table, [index], pointee_type=llvm.LLVMPointerType.opaque())
        value = TypeLoadOp.create(operands=[slot.results[0]], result_types=[llvm.LLVMPointerType.opaque()])
        self.region.last_block.add_ops([slot, value])
        return value.results[0]

    def parent_has_method(self):
        return self.parent and self.parent.method and self.parent.method == self.method

    def method_scope(self):
        method_scope = self
        while method_scope.parent_has_method():
            method_scope = method_scope.parent
        return method_scope

    def method_def_scope(self):
        method_scope = self
        while method_scope.parent_has_method() and method_scope.parent.parent_has_method():
            method_scope = method_scope.parent
        return method_scope

MASK64 = 0xFFFFFFFFFFFFFFFF
HASH_TABLE_ATTEMPTS = 1024

def splitmix64(seed):
    x = seed & MASK64
    while True:
        x = (x + 0x9E3779B97F4A7C15) & MASK64
        z = x
        z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9 & MASK64
        z = (z ^ (z >> 27)) * 0x94D049BB133111EB & MASK64
        z = z ^ (z >> 31)
        yield z & MASK64

def multiplier_candidates(seed):
    for z in splitmix64(seed):
        m = z | 1  # force odd
        yield m

def build_hashtable(scope, typ, conditional=()):
    all_ancestors = scope.ancestors(typ)
    EMPTY = 2**64 - 1
    TABLE_SIZE = 1 << (len(all_ancestors) - 1).bit_length()
    gen = multiplier_candidates(hash_id(typ.symbol().data))
    def insert(key, value, prime_candidate, table_size):
        h1 = (key * prime_candidate) & MASK64
        h1 = h1 ^ (h1 >> 32)
        h1 = h1 & (table_size - 1)
        if table1[h1] != EMPTY: return False
        table1[h1] = value
        return True
    def insert_ancestors(ancestors, table_size):
        for ancestor in ancestors:
            symbol = ancestor.symbol()
            entry = "conditional_parent" if symbol in conditional else symbol
            success = insert(hash_id(symbol.data), SymbolRefAttr(entry), prime_candidate, table_size)
            if not success: return False
        return True
    prime_candidate = next(gen)
    for i in range(HASH_TABLE_ATTEMPTS):
        table_size = TABLE_SIZE * 2 if i > 50 else TABLE_SIZE
        table1 = [EMPTY] * table_size
        prime_candidate = next(gen)
        ancestors = {ancestor.symbol():ancestor for ancestor in all_ancestors}.values()
        success = insert_ancestors(ancestors, table_size)
        if not success: continue
        #print(f"built hashtable for type {typ}.")
        array_attr = ArrayAttr([x if isinstance(x, SymbolRefAttr) else IntegerAttr.from_int_and_width(x, 64) for x in table1])
        prime_literal = IntegerAttr.from_int_and_width(prime_candidate, 64)
        return array_attr, prime_literal
    print(f"ancestors are: {all_ancestors}")
    raise Exception(f"could not build hash table for type {typ}.")

def build_offset_table(scope, typ):
    all_ancestors = scope.ancestors(typ)
    EMPTY = 2**64 - 1
    TABLE_SIZE = 1 << (len(all_ancestors) - 1).bit_length()
    gen = multiplier_candidates(hash_id(typ.symbol().data))
    def insert(key, value, prime_candidate, table_size):
        h1 = (key * prime_candidate) & MASK64
        h1 = h1 ^ (h1 >> 32)
        h1 = h1 & (table_size - 1)
        if table1[h1] != EMPTY: return False
        table1[h1] = value
        return True
    def insert_ancestors(ancestors, table_size):
        for ancestor in ancestors:
            success = insert(hash_id(ancestor.symbol().data), scope.offset_to(typ, ancestor) + vtable_buffer_size(), prime_candidate, table_size)
            if not success: return False
        return True
    prime_candidate = next(gen)
    for i in range(HASH_TABLE_ATTEMPTS):
        table_size = TABLE_SIZE * 2 if i > 50 else TABLE_SIZE
        table1 = [EMPTY] * table_size
        prime_candidate = next(gen)
        ancestors = {ancestor.symbol():ancestor for ancestor in all_ancestors}.values()
        success = insert_ancestors(ancestors, table_size)
        if not success: continue
        #print(f"built hashtable for type {typ}.")
        array_attr = ArrayAttr([IntegerAttr.from_int_and_width(x, 32) if x < 10000 else IntegerAttr.from_int_and_width(0, 32) for x in table1])
        return array_attr
    print(f"ancestors are: {all_ancestors}")
    raise Exception(f"could not build hash table for type {typ}.")
