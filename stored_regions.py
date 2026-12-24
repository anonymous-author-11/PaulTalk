from xdsl.dialects import arith, cf, func, llvm
from mid import AddrOfOp, SetOffsetOp, WrapOp
from region_codegen import PTR, RegionEmitter
from hi import Buffer, Coro, FatPtr, Union
from region_frames import RegionShape, region_type


def projection_paths(scope, typ):
    parts = RegionShape.of(scope.type_env, typ).parts
    paths = [".".join(("value", *part.path)) for part in parts]
    for group in scope.projection_groups(typ, paths):
        yield [parts[i].path for i in group]


def projectable(scope, typ):
    if not isinstance(typ, FatPtr): return False
    owner = scope.get_class(None, typ)
    return not owner.type_parameters and has_projector(scope, owner)


def has_projector(scope, owner):
    """Publish one projector for every application with the same fixed layout."""
    if owner.stored_projection is None:
        typ = owner.type()
        parts = RegionShape.of(scope.type_env, typ).parts
        groups = projection_paths(scope, typ)
        fixed = all(part.parameter is None for part in parts)
        available = (any(physical_path(scope, typ, path) for path in group) for group in groups)
        owner.stored_projection = fixed and all(available)
    return owner.stored_projection


def physical_path(scope, typ, path, *, definite=False):
    for index, name in enumerate(path):
        if not isinstance(typ, FatPtr): return False
        if name.startswith("$"):
            return index + 1 == len(path) and scope.get_class(None, typ).virtual_region(name) is not None
        owner = scope.get_class(None, typ)
        field = next((f for f in owner.fields() if f.declaration.name == "@" + name), None)
        if field is None: return False
        typ = scope.specialize([owner.type()], [typ], field.type())
        if definite and isinstance(typ, Union): return False
        typ = region_type(typ)
    return isinstance(typ, (FatPtr, Buffer, Coro))


def receiver_backings(scope, typ):
    """Map equivalent paths to a destination the declaring class can always read."""
    backings = {}
    for group in projection_paths(scope, typ):
        stored = next((path for path in group if physical_path(scope, typ, path, definite=True)), None)
        if stored is not None: backings.update(dict.fromkeys(group, ".".join(("self", *stored))))
    return backings


def result_sources(scope, layout, roots, constraints, *, owner=None):
    """Which result cells can the callee recover from its formal inputs?"""
    shape = layout.shape
    if shape is None or any(p.parameter is not None for p in shape.parts): return {}
    definite = (edge for edge in constraints._set if edge not in constraints.guards)
    equalities = ((a, b) for a, op, b in definite if op == "==" and a != b)
    equations = [(a, b) for a, b in equalities if "ret" in (a.split(".")[0], b.split(".")[0])]
    if not equations: return {}
    backings = None

    def resolve(source):
        nonlocal backings
        root, *path = source.split(".")
        if root not in roots: return None
        if physical_path(scope, roots[root], path): return source
        if not source.startswith("self.$") or not isinstance(roots[root], FatPtr): return None
        if backings is None: backings = receiver_backings(scope, owner or roots[root])
        return backings.get(tuple(path))

    sources = {}
    for part in shape.parts:
        name = ".".join(("ret", *part.path))
        for left, right in equations:
            if right.split(".")[0] == "ret": left, right = right, left
            if name != left and not name.startswith(left + "."): continue
            source = resolve(right + name[len(left):])
            if source is None: continue
            sources[part.path] = source
            break
    return sources


def projection(scope, owner):
    body = owner.self_scope(scope)
    typ = owner.type()
    shape = RegionShape.of(body.type_env, typ)
    if len(shape.parts) <= 1: return "ProjectLeaf"
    block = body.region.block
    _desc, value, table, cells = [block.insert_arg(PTR, i) for i in range(4)]
    emitter = RegionEmitter(body)
    tag = emitter.emit(llvm.LoadOp(value, PTR))
    nil = emitter.emit(AddrOfOp.from_string("nil_typ"))
    bits = emitter.emit(llvm.PtrToIntOp(tag))
    absent = emitter.emit(arith.Cmpi(bits, emitter.integer(0), "eq"))
    tagged = emitter.emit(arith.Cmpi(bits, emitter.emit(llvm.PtrToIntOp(nil)), "eq"))
    present_body = type(body)(body)
    empty_body = type(body)(body)
    for branch in (present_body, empty_body):
        writer = RegionEmitter(branch)
        raw = writer.emit(llvm.LoadOp(value, typ.base_typ()))
        wrapped = writer.emit(WrapOp.make(raw, typ))
        if branch is present_body:
            writer.block.add_op(SetOffsetOp.create(operands=[wrapped], attributes={"to_typ":typ.symbol()}))
        branch.symbol_table["value"] = wrapped
        branch.type_table["value"] = typ
        write_projection(branch, typ, shape, table, cells, branch is present_body)
        writer.block.add_op(func.Return())
    missing = emitter.emit(arith.OrI(absent, tagged))
    block.add_op(cf.ConditionalBranch(missing, empty_body.region.block, [], present_body.region.block, []))
    for branch in (present_body, empty_body): body.region.add_block(branch.region.detach_block(0))
    name = "_project_" + owner.symbol_name()
    op = func.FuncOp(name, ([PTR] * 4, []), region=body.region)
    scope.region.last_block.add_op(op)
    scope.comp_unit.toplevel_ops.append(op)
    return name


def write_projection(body, typ, shape, table, storage, present):
    emitter = RegionEmitter(body)
    paths = [".".join(("value", *part.path)) for part in shape.parts]
    for group in body.projection_groups(typ, paths):
        first = group[0]
        cell = emitter.offset(storage, emitter.integer(2 * first))
        names = [paths[i] for i in group if present or not shape.parts[i].path]
        handle = body.stored_region_handle(names)
        emitter.block.add_op(llvm.CallOp("InitRegionCell", cell, handle))
        for i in group: emitter.store(emitter.offset(table, emitter.integer(i)), cell)

