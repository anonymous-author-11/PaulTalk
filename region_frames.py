from dataclasses import dataclass, field
from itertools import chain

from hi import Buffer, Coro, FatPtr, Function, Nil, Nothing, SelfType, Tuple, TypeParameter, Union
from utils import is_value_type, normalize_constraint_name
from xdsl.dialects.builtin import ArrayAttr, DenseArrayBase, IntegerType


def region_type(typ):
    if not isinstance(typ, Union): return typ
    members = [member for member in typ.types.data if member != Nil()]
    return members[0] if len(members) == 1 else typ


def region_member(env, typ, part):
    typ = region_type(env.simplify(typ))
    if not isinstance(typ, FatPtr): return None
    cls = env.get_class(None, typ)
    if part.startswith("$"):
        candidates = [result for name, result in env.return_regions(cls, typ) if name == "self." + part]
        return next((result for result in candidates if all(env.subtype(result, other) for other in candidates)), None)
    member = next((member for member in cls.fields() if member.declaration.name == "@" + part), None)
    if member is None: raise ValueError(f"Region path {typ}.{part} does not name a field.")
    return cls.type_env.specialize([cls.type()], [typ], member.type())


def region_type_at(env, roots, name):
    root, *parts = name.split(".")
    typ = env.simplify(roots[root])
    for part in parts:
        typ = region_member(env, typ, part)
        if typ is None: return None
    return region_type(env.simplify(typ))


def generic_projections(env, root, typ, definitions):
    prefixes = set()
    for definition in definitions:
        local = type(env)(definition.defining_class.type_env)
        for param in definition.type_params: local.add_alias(FatPtr.basic(param.label.data), param)
        declared = local.simplify(definition.return_type())
        local.deconcretize()
        declared = local.simplify(declared)
        names = local.region_layout("ret", declared).names
        generic = (name for name in names if isinstance(region_type_at(local, {"ret":declared}, name), TypeParameter))
        prefixes.update(root + name.removeprefix("ret") for name in generic)
    names = env.region_layout(root, typ).names
    return {name:prefix for prefix in prefixes for name in names if name.startswith(prefix + ".")}


def input_paths(env, roots):
    paths = {}
    for position, (root, typ) in roots.items():
        if isinstance(region_type(env.simplify(typ)), TypeParameter): paths[root] = ("@" + position,)
        depth = len(normalize_constraint_name(root).split("."))
        for name in env.region_layout(root, typ).slots:
            parts = name.split(".")[depth:]
            if typed_region_path(env, typ, parts): paths[name] = ("@" + position, *parts)
    return paths


def typed_region_path(env, typ, parts):
    for part in parts:
        typ = region_member(env, typ, part)
        if typ is None or is_value_type(region_type(env.simplify(typ))): return False
        if part.startswith("$"): return True
    return False


@dataclass(frozen=True)
class RegionPart:
    path: tuple[str, ...]
    parameter: TypeParameter | None = None
    minimum: int = 0

    def input(self):
        return (not self.path and self.parameter is not None) or any(key.startswith("$") for key in self.path)

    def expand(self, env, typ):
        nested = RegionShape.of(env, typ)
        if not nested.parts and self.minimum: yield RegionPart(self.path)
        for part in nested.parts:
            minimum = part.minimum
            if part.parameter is not None and not part.path: minimum = max(minimum, self.minimum)
            yield RegionPart((*self.path, *part.path), part.parameter, minimum)


@dataclass(frozen=True)
class RegionShape:
    parts: tuple[RegionPart, ...]

    def rooted(self):
        if not self.parts: return RegionShape((RegionPart(()),))
        root = self.parts[0]
        if root.path or root.parameter is None: return self
        return RegionShape((RegionPart((), root.parameter, 1), *self.parts[1:]))

    def prefix_of(self, other):
        if len(self.parts) == 1 and other.parts:
            left, right = self.parts[0], other.parts[0]
            if left.path == right.path and left.parameter == right.parameter and left.minimum <= right.minimum: return True
        return self.parts == other.parts[:len(self.parts)]

    @classmethod
    def merge(cls, shapes):
        parts = {}
        for part in chain.from_iterable(shape.parts for shape in shapes):
            if part.path in parts and parts[part.path] != part: return None
            parts[part.path] = part
        return cls(tuple(parts[path] for path in sorted(parts)))

    @classmethod
    def of(cls, env, typ):
        typ = region_type(env.simplify(typ))
        if not typ or typ == Nothing() or is_value_type(typ): return cls(())
        if isinstance(typ, (TypeParameter, SelfType)): return cls((RegionPart((), typ),))
        if isinstance(typ, FatPtr): return env.region_shape(typ)
        return cls.build(env, typ)

    @classmethod
    def build(cls, env, typ):
        local = env
        declared = typ
        if isinstance(typ, FatPtr):
            owner = env.get_class(None, typ)
            local = type(env)(owner.type_env)
            local.deconcretize()
            declared = owner.type()
        names = local.region_layout("self", declared).names
        parts = []
        expanded = []
        for name in names:
            if any(name.startswith(root + ".") for root in expanded): continue
            path = tuple(name.split(".")[1:])
            member = region_type_at(local, {"self":declared}, name)
            if not isinstance(member, TypeParameter): parts.append(RegionPart(path))
            if not isinstance(member, TypeParameter): continue
            actual = env.specialize([declared], [typ], member) if declared != typ else member
            part = RegionPart(path, member, int(bool(path) and path[-1].startswith("$")))
            parts.extend(part.expand(env, actual))
            expanded.append(name)
        return cls(tuple(parts))

    def before(self, path):
        for index, part in enumerate(self.parts):
            if part.path == path: return RegionShape(self.parts[:index])
        raise KeyError(path)

    def inputs(self):
        selected = [i for i, part in enumerate(self.parts) if part.input()]
        return RegionShape(self.parts[:max(selected) + 1]) if selected else RegionShape(())

    def below(self, path):
        parts = (part for part in self.parts if part.path[:len(path)] == path)
        return RegionShape(tuple(RegionPart(part.path[len(path):], part.parameter, part.minimum) for part in parts))

    def reify(self, env, declared, actual):
        pairs = [(left, right) for left, right in zip(declared, actual) if right is not None]
        formal = [left for left, _right in pairs]
        concrete = [right for _left, right in pairs]
        parts = []
        for part in self.parts:
            if part.parameter is None: parts.append(part)
            if part.parameter is None: continue
            typ = env.specialize(formal, concrete, part.parameter)
            parts.extend(part.expand(env, typ))
        return RegionShape(tuple(parts))

    def aliases(self, target, root, graph):
        mapping = graph.var_mapping
        node = lambda part: mapping.get(".".join((root, *part.path)))
        paths = {}
        for part in target.parts:
            if not part.input() or node(part) is None: continue
            if any(source.path == part.path for source in self.parts): continue
            matches = (source for source in self.parts if source.input() and source.parameter == part.parameter)
            source = next((source for source in matches if node(source) == node(part)), None)
            if source is not None: paths[part.path] = source.path
        return paths


def needs_region_frame(env, result, inputs):
    if RegionShape.of(env, result).parts: return True
    roots = {f"arg${i}":(f"arg{i}", typ) for i, typ in enumerate(inputs)}
    return bool(input_paths(env, roots))


def init_needs_root(env, native, receiver, methods):
    # The receiver already exists. Its region is only a fallback for adapting constructor views.
    if isinstance(receiver, SelfType): return True
    actual = RegionShape.of(env, receiver)
    for method in methods:
        formal = RegionShape.of(native, method.definition.defining_class.cls.type())
        if formal != actual or any(part.parameter is not None for part in formal.parts): return True
    return False


@dataclass(frozen=True)
class RegionResult:
    # Compatible results share one positional group. Conflicting generic shapes use
    # a fixed directory [root cell, group per declared alternative], with no runtime type lookup.
    types: tuple
    shape: RegionShape | None

    @staticmethod
    def alternatives(typ):
        if isinstance(typ, Union):
            yield from chain.from_iterable(RegionResult.alternatives(member) for member in typ.types.data)
        elif typ is not None and typ not in (Nil(), Nothing()):
            yield typ

    @classmethod
    def of(cls, env, types):
        members = (env.simplify(t) for typ in types for t in cls.alternatives(typ))
        members = tuple(chain.from_iterable(cls.alternatives(typ) for typ in members))
        shapes = [RegionShape.of(env, typ) for typ in members]
        return cls(members, RegionShape.merge(shape.rooted() if shape.parts else shape for shape in shapes))

    @classmethod
    def for_type(cls, env, typ):
        layout = cls.of(env, [typ])
        if layout.shape is None: return layout
        shape = RegionShape.of(env, typ)
        return cls(layout.types, shape.rooted() if shape.parts else shape)

    @classmethod
    def for_method(cls, env, typ):
        typ = env.simplify(typ)
        # Self construction needs the complete result; field allocations need its declared view.
        if isinstance(typ, SelfType): return cls.of(env, (typ, typ.upper()))
        return cls.for_type(env, typ)

    def rooted(self):
        return RegionResult(self.types, self.shape.rooted()) if self.shape is not None else self

    def reify(self, env, types):
        types = tuple(types)
        assert len(types) == len(self.types)
        scalar = all(typ is None or is_value_type(env.simplify(typ)) for typ in types)
        if self.shape is not None and scalar:
            roots = tuple(part for part in self.shape.parts if not part.path)
            return RegionResult(types, RegionShape((RegionPart(()),) if roots else ()))
        shape = self.shape.reify(env, self.types, types) if self.shape is not None else None
        return RegionResult(types, shape)

    def names(self, env, root):
        if self.shape is not None: return [".".join((root, *part.path)) for part in self.shape.parts]
        names = (name for typ in self.types for name in env.region_layout(root, typ).names)
        return list(dict.fromkeys(names))

    def view(self, env, typ):
        typ = env.simplify(typ)
        return next((i for i, member in enumerate(self.types) if member is not None and env.simplify(member) == typ), None)

    def path_view(self, env, path, typ=None):
        for index, member in enumerate(self.types):
            shape = RegionShape.of(env, member)
            if not any(part.path == path for part in shape.parts): continue
            found = region_type_at(env, {"value":member}, ".".join(("value", *path)))
            if typ is None or found == env.simplify(typ): return index
        return None


def region_counts(env, typ, parameters):
    if isinstance(typ, TypeParameter) and typ not in parameters: typ = env.bound(typ)
    shape = RegionShape.of(env, typ)
    fixed = sum(part.parameter is None for part in shape.parts)
    count = lambda param, minimum: sum(part.parameter == param and part.minimum == minimum for part in shape.parts)
    counts = [count(param, minimum) for minimum in (0, 1) for param in parameters]
    formula = DenseArrayBase.from_list(IntegerType(64), [fixed, *counts])
    children = ()
    if isinstance(typ, (Tuple, Union)): children = typ.types.data
    elif isinstance(typ, FatPtr) and isinstance(typ.type_params, ArrayAttr): children = typ.type_params.data
    elif isinstance(typ, Buffer): children = (typ.elem_type,)
    elif isinstance(typ, Coro): children = (typ.input_type,)
    elif isinstance(typ, Function): children = typ.signature_types
    return ArrayAttr([formula, *(region_counts(env, child, parameters) for child in children)])


@dataclass
class RegionSignature:
    env: object
    roots: dict
    outputs: tuple
    graph: object
    inputs: dict = field(default_factory=dict)
    entries: dict = field(default_factory=dict)
    result: str = "ret"
    layout: RegionResult | None = None

    def types_at(self, name):
        types = [region_type_at(self.env, self.roots, name)]
        if name == self.result and self.layout.shape is None: types = []
        if name not in self.outputs or name.split(".")[0] != self.result: return types
        roots = ({self.result:member} for member in self.layout.types if member is not None)
        return [*types, *(region_type_at(self.env, root, name) for root in roots)]

    def supplies(self, path, shape):
        if self.result != "self" or path and path[0].startswith("@"): return True
        names = (".".join((self.result, *path, *part.path)) for part in shape.parts)
        return all(name in self.outputs for name in names)

    def path_parts(self, name):
        if name in self.inputs:
            yield from self.inputs[name]
            return
        mapping = self.graph.var_mapping
        node = mapping.get(name)
        for output in self.outputs:
            if output != name and (node is None or mapping.get(output) != node): continue
            name = output
            break
        yield from name.split(".")[1:]


@dataclass
class RegionCall:
    root: str
    typ: object
    names: tuple
    inputs: dict = field(default_factory=dict)
    required: bool = False
    roots: dict = field(default_factory=dict)
    layout: RegionResult | None = None
    derived: frozenset = frozenset()
