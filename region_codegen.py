from dataclasses import dataclass
from typing import NamedTuple
from hi import SelfType, needs_box_region

from mid import (
    AllocateOp, RegionStorage,
    AddrOfOp, WrapOp, UnwrapOp, ReturnOp, RegionAdapterOp, ClassParametersArrayOp, ClassContextOp,
    RestoreOutputRegionFrameOp, MaterializeRegionOp,
    RegionInputOp, RegionInputCellOp, RegionOutputOp, RegionContinuationOp, RegionEmptyOp, RegionSliceOp, RegionLoadOp,
    RegionViewOp, RegionUniformOp,
    RegionTableOp, RegionGroupOp, RegionInstallOp, RegionSizeOp, RegionSumOp, RegionPresentOp,
    RegionScalarOp,
    RegionStoreOp, RegionCopyOp, RegionFillOp, RegionCaptureOp, RegionCaptureGroupOp, RegionCaptureStoreOp,
)
from region_frames import RegionCall, RegionResult, RegionShape, RegionSignature, input_paths, region_type
from utils import function_needs_reabstraction, normalize_constraint_name, type_name
from xdsl.dialects import arith, func, llvm, scf
from xdsl.dialects.builtin import FunctionType, IntegerAttr, IntegerType, StringAttr, SymbolRefAttr, UnrealizedConversionCastOp
from xdsl.ir import Block, Region, SSAValue, TypeAttribute


PTR = llvm.LLVMPointerType.opaque()
I32 = IntegerType(32)
I64 = IntegerType(64)


def input_index(position):
    return 0 if position == "self" else int(position.removeprefix("arg$")) + 1


@dataclass
class RegionFrame:
    previous: SSAValue
    entries: tuple[SSAValue, ...]


class RegionTable(NamedTuple):
    pointer: SSAValue
    entries: tuple[SSAValue, ...] = ()


class RegionView(NamedTuple):
    pointer: SSAValue
    shape: RegionShape | None


class RegionInputs:
    def __init__(self, block, local_names=()):
        self.block = block
        self.last = block.last_op
        self.groups = {}
        self.cells = {}
        self.local_names = local_names
        self.local_cells = {}
        self.returns = []
        self.derived = {}
        self.entry = None
        self.local_cells_by_source = {}

    def bind(self, scope, sources):
        if sources:
            self.derived = sources
            self.entry = type(scope)(scope)

    def derived_cell(self, path):
        name = self.derived[path]
        if name in self.local_cells_by_source: return self.local_cells_by_source[name]
        entry = self.entry
        emitter = RegionEmitter(entry)
        handle = entry.region_from_source(name, cached=False)
        if handle is None: raise ValueError(f"Missing declared result source {name}")
        cell = entry.create_region_cell(handle=handle)
        self.insert(emitter)
        self.local_cells_by_source[name] = cell
        return cell

    def emitter(self, scope):
        emitter = RegionEmitter(scope)
        emitter.block = Block()
        return emitter

    def local_cell(self, scope, name):
        if name in self.local_cells: return self.local_cells[name]
        emitter = self.emitter(scope)
        cell = emitter.emit(AllocateOp.make(RegionStorage.cell))
        emitter.block.add_op(llvm.CallOp("InitRegionCell", cell, emitter.null()))
        self.insert(emitter)
        self.local_cells[name] = cell
        return cell

    def cleanup(self):
        ops = []
        for cell in self.local_cells.values():
            handle = llvm.LoadOp(cell, PTR)
            ops.extend((handle, llvm.CallOp("TryRemoveRegion", handle.results[0])))
        return ops

    def release_locals(self, block):
        if not self.local_cells: return
        for ret in self.returns: ret.parent_block().insert_ops_before(self.cleanup(), ret)
        if not isinstance(block.last_op, ReturnOp): block.add_ops(self.cleanup())

    def get(self, scope, path, typ=None, target=None, *, rooted=False):
        key = (path, typ, target, rooted)
        if key in self.groups: return self.groups[key]
        signature = scope.region_signature
        emitter = self.emitter(scope)
        if path and path[0].startswith("@"):
            position = path[0][1:]
            source_type = signature.entries[position][1]
            group = emitter.operation(RegionInputOp, index=IntegerAttr(input_index(position), I32))
            suffix = path[1:]
            shape = RegionShape.of(scope.type_env, source_type)
        else:
            group, shape = self.output(emitter, path, typ)
            suffix = path
        parent = group if suffix and not path[0].startswith("@") else None
        if suffix:
            offset = emitter.width(shape.before(suffix))
            group = emitter.offset(group, offset)
            shape = shape.below(suffix)
        if shape is not None and (typ is not None or rooted):
            target = shape.rooted() if rooted else target or RegionShape.of(scope.type_env, typ)
            if typ is not None: group = self.pad(emitter, path, group, shape, typ)
            fallback = lambda _path: emitter.operation(RegionLoadOp, parent or group)
            group = emitter.adapt(group, shape, target, fallback, parent=parent)
        self.insert(emitter)
        self.groups[key] = group
        return group

    def pad(self, emitter, path, group, shape, typ):
        if not path or not path[0].startswith("@"): return group
        if len(shape.parts) != 1 or shape.parts[0].parameter is None: return group
        size = emitter.width(RegionShape.of(emitter.scope.type_env, typ))
        return emitter.operation(RegionViewOp, group, size, emitter.operation(RegionScalarOp))

    def output(self, emitter, path, typ):
        scope = emitter.scope
        layout = scope.region_signature.layout
        if self.derived: return RegionView(self.reconstruct(emitter, layout.shape), layout.shape)
        group = emitter.operation(RegionOutputOp)
        if layout.shape is not None or not path and typ is None: return RegionView(group, layout.shape)
        index = layout.path_view(scope.type_env, path, typ)
        if index is None: raise ValueError(f"No output view contains {'.'.join(path)} with type {typ}.")
        group = emitter.operation(RegionLoadOp, emitter.offset(group, emitter.integer(index + 1)))
        return RegionView(group, RegionShape.of(scope.type_env, layout.types[index]).rooted())

    def reconstruct(self, emitter, shape):
        cells = [self.derived_cell(part.path) if part.path in self.derived else None for part in shape.parts]
        if None not in cells: return emitter.table(cells)
        group = emitter.operation(RegionOutputOp)
        for i, cell in enumerate(cells):
            if cell is None: cells[i] = emitter.operation(RegionLoadOp, emitter.offset(group, emitter.integer(i)))
        return emitter.table(cells)

    def cell(self, scope, path):
        if path in self.cells: return self.cells[path]
        if path in self.derived: return self.derived_cell(path)
        group = self.get(scope, path, rooted=True)
        emitter = self.emitter(scope)
        value = emitter.operation(RegionLoadOp, group)
        self.insert(emitter)
        self.cells[path] = value
        return value

    def output_cell(self, scope, index):
        emitter = self.emitter(scope)
        table = emitter.operation(RegionOutputOp)
        value = emitter.operation(RegionLoadOp, emitter.offset(table, emitter.integer(index)))
        self.insert(emitter)
        return value

    def insert(self, emitter):
        ops = list(emitter.block.ops)
        if not ops: return
        for op in ops: emitter.block.detach_op(op)
        if self.last is not None: self.block.insert_ops_after(ops, self.last)
        elif self.block.first_op is not None: self.block.insert_ops_before(ops, self.block.first_op)
        else: self.block.add_ops(ops)
        self.last = ops[-1]


class RegionEmitter:
    def __init__(self, scope):
        self.scope = scope
        self.block = scope.region.last_block
        self.cells = {}

    def cell(self, info, name, backing=None):
        # Reuse equivalent destinations only while building this call's frame.
        if backing is None and name == self.scope.region_continuation: return self.scope.output_region_frame_operand(info, name)
        signature = self.scope.region_signature
        aliases = signature.graph.var_mapping if signature else {}
        # Allocation-plan coalescing does not make existing handles interchangeable.
        # Fallback snapshots also stay separate from caller-owned destinations.
        key = (backing, aliases.get(name, name))
        if key in self.cells: return self.cells[key]
        if backing is None: cell = self.scope.output_region_frame_operand(info, name)
        else: cell = self.scope.create_region_cell(handle=backing(name))
        self.cells[key] = cell
        return cell

    def emit(self, op):
        self.block.add_op(op)
        return op.results[0]

    def operation(self, cls, *operands, typ=PTR, **attributes):
        return self.emit(cls.create(operands=operands, attributes=attributes, result_types=[typ]))

    def integer(self, value, typ=I64):
        return self.emit(arith.Constant.from_int_and_width(value, typ))

    def null(self):
        return self.emit(llvm.ZeroOp.create(result_types=[PTR]))

    def width(self, shape):
        fixed = sum(part.parameter is None for part in shape.parts)
        counts = []
        for minimum in (0, 1):
            parameters = [self.parameter(part.parameter) for part in shape.parts if part.parameter is not None and part.minimum == minimum]
            if not parameters and minimum: continue
            attrs = {"base":IntegerAttr(fixed if minimum == 0 else 0, I64), "minimum":IntegerAttr(minimum, I64)}
            counts.append(self.operation(RegionSizeOp, *parameters, typ=I64, **attrs))
        return counts[0] if len(counts) == 1 else self.sum(counts)

    def sum(self, values):
        return self.operation(RegionSumOp, *values, typ=I64, base=IntegerAttr(0, I64))

    def parameter(self, typ):
        source = self.scope.region.last_block
        previous = source.last_op
        typ = self.scope.simplify(typ)
        parameter = self.scope.get_parameterization(typ)
        if source is not self.block:
            ops = list(source.ops)
            generated = ops[ops.index(previous) + 1:] if previous is not None else ops
            for op in generated: self.block.add_op(source.detach_op(op))
        if parameter.type != PTR: parameter = self.emit(UnrealizedConversionCastOp(operands=[parameter], result_types=[PTR]))
        return parameter

    def offset(self, table, index):
        return self.operation(RegionSliceOp, table, index)

    def table(self, cells):
        if not cells: return self.null()
        return self.operation(RegionTableOp, *cells)

    def projected_group(self, descriptor, value):
        width = self.operation(RegionSizeOp, descriptor, typ=I64, base=IntegerAttr(0, I64), minimum=IntegerAttr(1, I64))
        table = self.operation(RegionGroupOp, width)
        storage = self.operation(RegionGroupOp, self.emit(arith.Addi(width, width)))
        self.project(descriptor, value, table, storage)
        return table

    def project(self, descriptor, value, table, storage):
        if descriptor.type != PTR: descriptor = self.emit(UnrealizedConversionCastOp(operands=[descriptor], result_types=[PTR]))
        if value.type != PTR: value = self.emit(UnrealizedConversionCastOp(operands=[value], result_types=[PTR]))
        self.block.add_op(llvm.CallOp("ProjectStored", descriptor, value, table, storage))

    def adapt(self, source, incoming, outgoing, fallback, inputs=False, paths=None, parent=None):
        if incoming == outgoing: return source
        if not outgoing.parts: return self.null()
        if outgoing.prefix_of(incoming): return source
        if parent is not None and len(incoming.parts) == 1 and outgoing == incoming.rooted():
            return self.operation(RegionViewOp, source, self.width(incoming), parent)
        part = outgoing.parts[0] if len(outgoing.parts) == 1 else None
        path = part.path if part is not None else ()
        if paths: path = paths.get(path, path)
        nested = incoming.below(path).parts if part is not None else ()
        if part is not None and part.parameter is not None and len(nested) == 1 and nested[0].parameter is None:
            index = self.width(incoming.before(path))
            if inputs: cell = self.operation(RegionInputCellOp, source, index, fallback(part.path))
            else: cell = self.operation(RegionLoadOp, self.offset(source, index))
            return self.uniform(cell, outgoing, inputs)
        table = self.operation(RegionGroupOp, self.width(outgoing))
        for index, part in enumerate(outgoing.parts):
            offset = self.width(RegionShape(outgoing.parts[:index]))
            target = self.offset(table, offset)
            path = paths.get(part.path, part.path) if paths else part.path
            self.adapt_part(target, source, incoming, part, path, fallback, inputs)
        return table

    def adapt_part(self, target, source, incoming, part, path, fallback, inputs):
        if inputs and not part.input(): return self.clear(target, part)
        present = any(candidate.path == path for candidate in incoming.parts)
        subparts = incoming.below(path).parts
        uniform = part.parameter is not None and len(subparts) == 1 and subparts[0].parameter is None
        if present:
            offset = self.width(incoming.before(path))
            if part.parameter is not None and not uniform: cell = self.offset(source, offset)
            elif inputs: cell = self.operation(RegionInputCellOp, source, offset, fallback(part.path))
            else: cell = self.operation(RegionLoadOp, self.offset(source, offset))
        else: cell = fallback(part.path)
        if part.parameter is None:
            self.store(target, cell)
            return
        size = self.width(RegionShape((part,)))
        operation = RegionCopyOp if present and not uniform else RegionFillOp
        if inputs and operation == RegionCopyOp:
            # An omitted input table has no slice, at any offset. Repeat its backing cell.
            absent = self.emit(arith.Cmpi(self.emit(llvm.PtrToIntOp(source)), self.integer(0), "eq"))
            backing = self.operation(RegionUniformOp, fallback(part.path))
            cell = self.emit(arith.Select(absent, backing, cell))
        if operation == RegionCopyOp and part.minimum:
            self.store(target, fallback(part.path))
            size = self.width(RegionShape.of(self.scope.type_env, part.parameter))
        self.block.add_op(operation.create(operands=[target, self.integer(0), cell, size]))

    def source(self, root, typ, shape=None):
        signature = self.scope.region_signature
        if signature is None: return None
        root = normalize_constraint_name(root)
        mapping = signature.graph.var_mapping
        if root not in mapping: return None
        typ = region_type(self.scope.simplify(typ))
        for name in (*signature.outputs, *signature.inputs):
            if mapping.get(name) != mapping[root]: continue
            path = tuple(signature.path_parts(name))
            wanted = shape or RegionShape.of(self.scope.type_env, typ)
            from_output = not path or not path[0].startswith("@")
            available = signature.layout.shape if from_output else None
            same_layout = available is not None and wanted.prefix_of(available.below(path))
            if typ not in signature.types_at(name) and not same_layout: continue
            if from_output and available is None and signature.layout.path_view(self.scope.type_env, path, typ) is None: continue
            if not signature.supplies(path, wanted): continue
            return self.scope.region_inputs.get(self.scope, path, typ, wanted)
        return None

    def group(self, info, root, typ, inputs=False, shape=None, names=None):
        root = normalize_constraint_name(root)
        declared = RegionShape.of(self.scope.type_env, typ)
        if inputs: declared = declared.inputs()
        shape = shape or declared
        if not shape.parts: return RegionTable(self.null())
        supplied = lambda part: names is None or ".".join((root, *part.path)) in names
        selected = lambda part: (not inputs or part.input()) and supplied(part)
        positions = [index for index, part in enumerate(shape.parts) if selected(part)]
        if not positions: return RegionTable(self.null())
        shape = RegionShape(shape.parts[:positions[-1] + 1])
        source = None
        if inputs and shape == declared: source = self.input_source(root, typ)
        if source is None: source = self.source(root, typ, shape)
        if source is not None: return RegionTable(source)
        part = shape.parts[0] if len(shape.parts) == 1 else None
        name = ".".join((root, *part.path)) if part is not None else root
        if part is not None and part.parameter is not None and self.source(name, part.parameter) is None:
            cell = self.cell(info, name)
            return RegionTable(self.uniform(cell, shape, inputs), (cell,))
        table = self.operation(RegionGroupOp, self.width(shape))
        entries = []
        for index, part in enumerate(shape.parts):
            offset = self.width(RegionShape(shape.parts[:index]))
            slot = self.offset(table, offset)
            name = ".".join((root, *part.path))
            cell = self.fill_part(info, name, slot, part, selected(part))
            if cell is not None: entries.append(cell)
        return RegionTable(table, tuple(entries))

    def uniform(self, cell, shape, inputs):
        group = self.operation(RegionUniformOp, cell)
        if not inputs: return group
        return self.operation(RegionViewOp, group, self.width(shape), self.null())

    def fill_part(self, info, name, slot, part, selected):
        if not selected: return self.clear(slot, part)
        source = self.source(name, part.parameter) if part.parameter is not None else None
        if source is not None:
            if part.minimum: self.store(slot, self.cell(info, name))
            size = self.width(RegionShape.of(self.scope.type_env, part.parameter))
            self.block.add_op(RegionCopyOp.create(operands=[slot, self.integer(0), source, size]))
            return None
        cell = self.cell(info, name)
        if part.parameter is None: self.store(slot, cell)
        else:
            size = self.width(RegionShape((part,)))
            self.block.add_op(RegionFillOp.create(operands=[slot, self.integer(0), cell, size]))
        return cell

    def clear(self, slot, part):
        if part.parameter is None:
            self.store(slot, self.null())
            return
        size = self.width(RegionShape((part,)))
        self.block.add_op(RegionFillOp.create(operands=[slot, self.integer(0), self.null(), size]))

    def store(self, slot, cell):
        self.block.add_op(RegionStoreOp.create(operands=[slot, self.integer(0), cell]))

    def input_source(self, root, typ):
        signature = self.scope.region_signature
        if signature is None: return None
        root = normalize_constraint_name(root)
        mapping = signature.graph.var_mapping
        if root not in mapping: return None
        for position, (name, source_type) in signature.entries.items():
            if mapping.get(name) != mapping[root]: continue
            if self.scope.simplify(source_type) != self.scope.simplify(typ): continue
            return self.scope.region_inputs.get(self.scope, ("@" + position,))
        return None

    def inputs(self, info, roots):
        groups = {}
        entries = []
        for position, (root, typ) in roots.items():
            group, cells = self.group(info, root, typ, inputs=True)
            groups[input_index(position)] = group
            entries.extend(cells)
        if not groups: return RegionTable(self.null())
        null = self.null()
        table = self.table([groups.get(index, null) for index in range(max(groups) + 1)])
        return RegionTable(table, tuple(entries))

    def freeze(self, info, roots, owner):
        groups = []
        required = {path[0][1:] for path in input_paths(self.scope.type_env, roots).values()}
        for position, (root, typ) in roots.items():
            if position not in required: continue
            shape = RegionShape.of(self.scope.type_env, typ).inputs()
            if not shape.parts: continue
            group, _cells = self.group(info, root, typ, inputs=True)
            count = self.width(shape)
            count = self.operation(RegionPresentOp, group, count, typ=I64)
            groups.append((input_index(position), group, count))
        if not groups: return self.null()
        count = max(index for index, _group, _size in groups) + 1
        size = self.sum([width for _index, _group, width in groups])
        frame = self.operation(RegionCaptureOp, owner, size, count=IntegerAttr(count, I32))
        null = self.null()
        frozen = {}
        start = self.integer(0)
        for index, group, width in groups:
            attrs = {"inputs":IntegerAttr(count, I32)}
            frozen[index] = self.operation(RegionCaptureGroupOp, frame, group, width, start, **attrs)
            start = self.sum([start, width])
        for index in range(count):
            attrs = {"index":IntegerAttr(index, I32)}
            self.block.add_op(RegionCaptureStoreOp.create(operands=[frame, frozen.get(index, null)], attributes=attrs))
        return frame

    def set_frame(self, info, names, continuation, unused, call):
        names = tuple(name for name in names if name != continuation)
        call = call or RegionCall(info.id, None, names)
        if call.derived and all(p.path in call.derived for p in call.layout.shape.parts):
            names = ()
            call.required = bool(call.roots)
        inherited = self.scope.region_continuation
        forwarding = not names and continuation and continuation != unused and not call.required
        if forwarding and continuation == inherited and self.scope.region_slot_names == (inherited,): return None
        if not names and not continuation and not call.roots:
            if not call.required: return None
            return RegionFrame(self.operation(RegionEmptyOp), ())
        cont = self.null()
        if continuation == unused and continuation: cont = self.scope.create_region_cell(unused=True)
        elif continuation: cont = self.cell(info, continuation)
        if call.typ is not None:
            outputs, cells = self.results(info, call)
        else:
            cells = tuple(self.cell(info, name) for name in names)
            outputs = self.table(cells)
        inputs, input_cells = self.inputs(info, call.roots)
        previous = self.operation(RegionInstallOp, outputs, inputs, cont)
        entries = (*cells, *input_cells, cont) if continuation else (*cells, *input_cells)
        return RegionFrame(previous, entries)

    def results(self, info, call):
        layout = call.layout or RegionResult.of(self.scope.type_env, [call.typ])
        if call.derived:
            parts = layout.shape.parts
            if all(p.path in call.derived for p in parts): return RegionTable(self.null())
            source = self.source(call.root, call.typ, layout.shape)
            if source is not None: return RegionTable(source)
            cells = [self.null() if p.path in call.derived else self.cell(info, ".".join((call.root, *p.path))) for p in parts]
            return RegionTable(self.table(cells), tuple(cell for cell, p in zip(cells, parts) if p.path not in call.derived))
        names = call.names if call.root in self.scope.uninitialized_regions else None
        if layout.shape is not None: return self.group(info, call.root, call.typ, shape=layout.shape, names=names)
        source = self.result_source(call.root)
        if source is not None:
            supplied = self.scope.region_signature.layout.types
            pairs = zip(supplied, layout.types)
            same = lambda left, right: right is None or self.scope.simplify(left) == self.scope.simplify(right)
            if len(supplied) == len(layout.types) and all(same(a, b) for a, b in pairs): return RegionTable(source)
        root = self.operation(RegionLoadOp, source) if source is not None else self.cell(info, call.root)
        groups = []
        entries = []
        for typ in layout.types:
            shape = RegionShape.of(self.scope.type_env, typ).rooted() if typ is not None else RegionShape(())
            group, cells = self.group(info, call.root, typ, shape=shape)
            groups.append(group)
            entries.extend(cells)
        return RegionTable(self.table([root, *groups]), tuple(entries))

    def result_source(self, root):
        signature = self.scope.region_signature
        if signature is None or signature.layout.shape is not None: return None
        mapping = signature.graph.var_mapping
        node = mapping.get(normalize_constraint_name(root))
        if node is None or node != mapping.get(signature.result): return None
        return self.scope.region_inputs.get(self.scope, ())


@dataclass
class RegionAdapter:
    view: object
    method: object
    result: TypeAttribute
    inputs: dict
    layout: RegionResult
    signature: RegionSignature
    getter: str | None = None
    derived: dict | None = None

    def symbol(self):
        owner = self.view.owner.symbol_name()
        return SymbolRefAttr(self.method.definition.qualified_name() + "_from_" + type_name(self.view.target) + "_in_" + owner)

    def select(self, block):
        address = AddrOfOp.from_symbol(self.symbol())
        wrapped = WrapOp.make(address.results[0])
        block.add_ops([address, wrapped, ReturnOp.create(operands=[wrapped.results[0]])])

    def needed(self):
        if self.adapts_class_parameters(): return True
        # Equal storage sizes do not make two LLVM call signatures compatible.
        if self.entry_signature() != self.method.definition.native_signature(): return True
        return self.adapts_regions()

    def entry_signature(self):
        native = self.method.definition.native_signature()
        count = len(native.inputs) - self.method.definition.arity
        inputs = [*native.inputs.data[:count], *(typ.base_typ() for typ in self.view.declared.broad_param_types())]
        result = self.view.declared.broad_return_type()
        return FunctionType.from_lists(inputs, [result.base_typ()] if result else [])

    def can_use_direct_entry(self):
        if not self.derived or not self.method.definition.has_result_entry(): return False
        if self.adapts_class_parameters() or self.entry_signature() != self.method.definition.native_signature(): return False
        return all(self.matches_input(pos, typ) for pos, (_, typ) in self.signature.entries.items() if pos in self.inputs)

    def matches_input(self, position, typ):
        env = self.method.type_env
        source = RegionShape.of(env, self.inputs.get(position))
        return source.inputs() == RegionShape.of(env, typ).inputs()

    def adapts_regions(self):
        if self.derived: return True
        if self.getter is not None: return True
        if self.view.behavior.name == "init": return False
        signature = self.signature
        env = self.method.type_env
        incoming = self.layout.reify(env, [env.simplify(typ) for typ in self.layout.types])
        target = self.output_layout(env)
        outgoing = target.reify(env, [env.simplify(typ) for typ in target.types])
        if incoming.shape is None or outgoing.shape is None:
            if incoming != outgoing: return True
        elif outgoing.shape.parts and incoming.shape != outgoing.shape: return True
        groups = {path[0][1:] for path in signature.inputs.values()}
        return any(not self.matches_input(pos, typ) for pos, (_, typ) in signature.entries.items() if pos in groups)

    def output_layout(self, env):
        layout = self.signature.layout
        types = [self.view.owner.type() if isinstance(typ, SelfType) else typ for typ in layout.types]
        return layout.reify(env, types)

    def class_parameters(self):
        parameters = self.method.definition.defining_class.type_parameters
        return [self.method.type_env.simplify(typ) for typ in parameters]

    def adapts_class_parameters(self):
        if "self" in self.inputs: return False
        parameters = self.class_parameters()
        return bool(parameters) and parameters != self.view.owner.type_parameters

    def call_arguments(self, body):
        arguments = list(body.region.block.args)
        target = self.method.definition.native_behavior().broad_param_types()
        offset = len(arguments) - len(target)
        for i, (param, typ) in enumerate(zip(self.method.definition.params, target)):
            if arguments[offset + i].type == typ.base_typ(): continue
            value = body.symbol_table[param.name]
            source = body.type_table[param.name]
            region = body.input_region_handle(param.name) if needs_box_region(source, typ) else None
            cast = body.cast(value, source, typ, region)
            raw = UnwrapOp.create(operands=[cast.result], result_types=[typ.base_typ()])
            body.region.last_block.add_ops([cast, raw])
            arguments[offset + i] = raw.results[0]
        if not self.adapts_class_parameters(): return arguments
        types = [body.get_parameterization(typ) for typ in self.class_parameters()]
        parameters = ClassParametersArrayOp.create(operands=types, result_types=[PTR, PTR])
        values = body.symbol_table["local_parameterizations"]
        called_type = body.symbol_table["called_type"]
        context = ClassContextOp.create(operands=[values, parameters.result, parameters.bound, called_type], result_types=[PTR])
        body.region.last_block.add_ops([parameters, context])
        arguments[0] = context.results[0]
        return arguments

    def codegen(self, scope):
        name = self.symbol().root_reference.data
        if name in scope.comp_unit.codegenned: return
        definition = self.method.definition
        owner = self.view.owner
        body = owner.self_scope(scope)
        body.method = self.method
        body.type_env = type(scope.type_env)(self.method.type_env)
        body.region_signature = self.signature
        body.region_mapping = {}
        body.output_region_slots = {}
        if "self" in self.inputs:
            definition.wrap_self(body)
            actual = body.simplify(owner.type())
            cast = body.cast(body.symbol_table["self"], body.type_table["self"], actual)
            body.region.last_block.add_op(cast)
            body.symbol_table["self"] = cast.results[0]
            body.type_table["self"] = actual
        arguments = self.view.declared.broad_param_types()
        params = [body.simplify(param.type(definition.defining_class.type_env)) for param in definition.params]
        # The adapter forwards function values unchanged; their callee performs any needed reabstraction.
        bindings = [abi if function_needs_reabstraction(abi, typ) else typ for abi, typ in zip(arguments, params)]
        definition.wrap_params(body, arguments, bindings)
        arguments = self.call_arguments(body)
        native = definition.native_signature()
        if [arg.type for arg in arguments] != list(native.inputs):
            raise ValueError(f"Adapter for {definition.qualified_name()} does not match its native argument types")
        previous = self.install_frame(body) if self.adapts_regions() else None
        call = func.Call(self.method.symbol(), arguments, native.outputs.data)
        body.region.last_block.add_op(call)
        if previous is not None: body.region.last_block.add_op(RestoreOutputRegionFrameOp.make(previous))
        self.return_value(body, call)
        signature = self.entry_signature()
        if [arg.type for arg in body.region.block.args] != list(signature.inputs):
            raise ValueError(f"Adapter for {definition.qualified_name()} does not match its entry argument types")
        prepared = name
        if not self.method.definition.params and "self" in self.inputs and self.can_use_direct_entry():
            prepared = name + "_prepare"
            block = Block(arg_types=signature.inputs.data)
            address = AddrOfOp.from_string(prepared)
            target = func.Call(definition.qualified_name() + "$result_entry", [address.results[0]], [PTR])
            call = llvm.CallIndirectOp(target.results[0], *block.args, return_type=signature.outputs.data[0])
            block.add_ops([address, target, call, func.Return(call.results[0])])
            entry = func.FuncOp(name, signature, region=Region([block]))
            scope.region.last_block.add_op(entry)
            scope.comp_unit.toplevel_ops.append(entry)
        attrs = {"sym_name":StringAttr(prepared), "function_type":signature}
        function = RegionAdapterOp.create(attributes=attrs, regions=[body.region])
        scope.region.last_block.add_op(function)
        scope.comp_unit.toplevel_ops.append(function)
        scope.comp_unit.codegenned.add(name)

    def install_frame(self, body):
        emitter = RegionEmitter(body)
        incoming = self.layout.reify(body.type_env, [body.simplify(typ) for typ in self.layout.types])
        target = self.output_layout(body.type_env)
        outgoing = target
        if target.shape is not None:
            outgoing = target.reify(self.method.type_env, [self.method.type_env.simplify(typ) for typ in target.types])
        if self.getter is not None:
            outputs = self.getter_output(body, emitter)
        elif self.derived:
            inputs = RegionInputs(body.region.block)
            inputs.bind(body, self.derived)
            outputs = inputs.reconstruct(emitter, incoming.shape)
        else:
            outputs = emitter.operation(RegionOutputOp) if incoming.shape is None or incoming.shape.parts else emitter.null()
        outputs = self.adapt_result(body, emitter, outputs, incoming, outgoing)
        inputs = self.input_groups(body, emitter)
        cont = emitter.operation(RegionContinuationOp) if self.method.definition.uses else emitter.null()
        return emitter.operation(RegionInstallOp, outputs, inputs, cont)

    def getter_output(self, body, emitter):
        descriptor = body.region.block.args[2]
        projected = type(body)(body)
        writer = RegionEmitter(projected)
        value = projected.projection_value("self." + self.getter)
        projected.region.block.add_op(scf.Yield(writer.projected_group(descriptor, value)))
        supplied = Block()
        current = RegionOutputOp.create(result_types=[PTR])
        supplied.add_ops([current, scf.Yield(current.results[0])])
        address = emitter.emit(llvm.PtrToIntOp(descriptor))
        present = emitter.emit(arith.Cmpi(address, emitter.integer(0), "ne"))
        return emitter.emit(scf.If(present, [PTR], projected.region, [supplied]))

    def return_value(self, body, call):
        if not call.results:
            body.region.last_block.add_op(func.Return())
            return
        source = self.method.definition.native_behavior().broad_return_type()
        target = self.view.declared.broad_return_type()
        if source.base_typ() == target.base_typ():
            body.region.last_block.add_op(func.Return(call.results[0]))
            return
        typ = self.method.return_type()
        wrapped = WrapOp.make(call.results[0], source)
        narrowed = body.cast(wrapped.result, source, typ)
        region = None
        if needs_box_region(typ, target):
            emitter = RegionEmitter(body)
            output = emitter.operation(RegionOutputOp)
            region = emitter.operation(MaterializeRegionOp, emitter.operation(RegionLoadOp, output))
        cast = body.cast(narrowed.result, typ, target, region)
        raw = UnwrapOp.create(operands=[cast.result], result_types=[target.base_typ()])
        body.region.last_block.add_ops([wrapped, narrowed, cast, raw, func.Return(raw.results[0])])

    def adapt_result(self, body, emitter, outputs, incoming, outgoing):
        if incoming == outgoing: return outputs
        root_cell = lambda _path: emitter.operation(RegionLoadOp, outputs)
        if outgoing.shape is None:
            groups = [self.result_group(body, emitter, outputs, incoming, typ) for typ in outgoing.types]
            return emitter.table([root_cell(()), *groups])
        if incoming.shape is not None:
            # Hidden fields may share an exposed destination through the class's region bindings.
            paths = incoming.shape.aliases(outgoing.shape, self.signature.result, self.signature.graph)
            fallback = self.hidden_results(body, emitter, root_cell)
            return emitter.adapt(outputs, incoming.shape, outgoing.shape, fallback, paths=paths)
        typ = self.signature.roots["ret"]
        actual = self.method.type_env.simplify(typ)
        index = incoming.view(body.type_env, actual)
        if index is None: index = incoming.view(body.type_env, self.result)
        if index is None: raise ValueError(f"No typed output view for {self.method}.")
        group = emitter.operation(RegionLoadOp, emitter.offset(outputs, emitter.integer(index + 1)))
        if incoming.types[index] == actual: return group
        shape = RegionShape.of(body.type_env, incoming.types[index])
        return emitter.adapt(group, shape, outgoing.shape, root_cell)

    def hidden_results(self, body, emitter, root_cell):
        # A hidden object may live in an input region. Its private fields
        # must survive with that object even when the caller drops the result.
        definition = self.method.definition
        sources = definition.derived_results(body)
        if not sources: return root_cell

        def cell(path):
            parents = (path[:end] for end in range(len(path) - 1, 0, -1))
            name = next((sources[p] for p in parents if p in sources), None)
            if name is None: return root_cell(path)
            return emitter.cell(definition.info, name, body.input_region_handle)

        return cell

    def result_group(self, body, emitter, outputs, incoming, typ):
        actual = self.method.type_env.simplify(typ)
        if actual is None: return emitter.null()
        shape = RegionShape.of(body.type_env, actual).rooted()
        root_cell = lambda _path: emitter.operation(RegionLoadOp, outputs)
        if incoming.shape is not None:
            if len(incoming.shape.parts) == 1: shape = RegionShape.of(body.type_env, typ).rooted()
            return emitter.adapt(outputs, incoming.shape, shape, root_cell)
        index = incoming.view(body.type_env, actual)
        if index is None: raise ValueError(f"No typed output view for {typ}.")
        return emitter.operation(RegionLoadOp, emitter.offset(outputs, emitter.integer(index + 1)))

    def input_groups(self, body, emitter):
        signature = self.signature
        groups = {}
        required = {path[0][1:] for path in signature.inputs.values()}
        for position, (root, typ) in signature.entries.items():
            if position not in required: continue
            if not RegionShape.of(self.method.type_env, typ).parts: continue
            if not input_paths(body.type_env, {position:(root, typ)}): continue
            incoming = RegionShape.of(body.type_env, self.inputs.get(position)).inputs()
            roots = {position:(root, self.inputs.get(position))}
            if not input_paths(body.type_env, roots): incoming = RegionShape(())
            outgoing = RegionShape.of(signature.env, typ).inputs()
            if not outgoing.parts: continue
            index = 0 if position == "self" else int(position.removeprefix("arg$")) + 1
            source = emitter.null()
            if incoming.parts: source = emitter.operation(RegionInputOp, index=IntegerAttr(index, IntegerType(32)))
            fallback = lambda path: emitter.cell(self.method.definition.info, ".".join((root, *path)), body.input_region_handle)
            paths = incoming.aliases(outgoing, root, signature.graph)
            same = incoming == RegionShape.of(body.type_env, typ).inputs()
            groups[index] = source if same else emitter.adapt(source, incoming, outgoing, fallback, inputs=True, paths=paths)
        null = emitter.null()
        return emitter.table([groups.get(index, null) for index in range(max(groups, default=-1) + 1)])


def call_regions(scope, root, typ, names, roots):
    # Receiver tables describe the declared class view, even when the value has type Self.
    if "self" in roots:
        name, receiver = roots["self"]
        if isinstance(receiver, SelfType): roots = roots | {"self":(name, receiver.upper())}
    paths = input_paths(scope.type_env, roots)
    needed = {path[0][1:] for path in paths.values()}
    roots = {position:pair for position, pair in roots.items() if position in needed}
    required = bool(paths) or bool(RegionShape.of(scope.type_env, typ).parts)
    call = RegionCall(root, typ, tuple(dict.fromkeys((*names, *paths))), paths, required)
    call.roots = roots
    return call
