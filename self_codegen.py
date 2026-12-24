from dataclasses import dataclass

from hi import Coro, FatPtr, Nil, TypeParameter, Union
from mid import (
    AllocateOp, ClassParametersOp, MaterializeRegionOp, NewOp, RegionLoadOp, RegionOutputOp,
    RegionInputsOp, RegionInstallOp, RegionContinuationOp, RestoreOutputRegionFrameOp,
    SelfCallOp, SetFieldOp, SetOffsetOp, UnwrapOp, WrapOp,
)
from region_frames import RegionCall, RegionResult, RegionShape
from region_codegen import RegionEmitter
from stored_regions import projectable
from xdsl.dialects import arith, func, llvm
from xdsl.dialects.builtin import DenseArrayBase, IntegerAttr, IntegerType, StringAttr, SymbolRefAttr


PTR = llvm.LLVMPointerType.opaque()


def initialize_fields(scope, owner, value, destination):
    for field in owner.fields():
        if not field.needs_storage() or not field.nullable(): continue
        typ = field.type()
        actual = scope.specialize([owner.type()], [value.type], typ)
        members = actual.types.data if isinstance(actual, Union) else ()
        has_region = any(isinstance(member, (FatPtr, TypeParameter, Coro)) for member in members)
        has_region = has_region and all(isinstance(member, (FatPtr, TypeParameter, Coro, Nil)) for member in members)
        region = destination(field.declaration.name.removeprefix("@")) if has_region else None
        if has_region and region is None: raise ValueError(f"Missing destination for {owner.name}.{field.declaration.name}")
        nil = AllocateOp.make(llvm.LLVMArrayType.from_size_and_type(0, IntegerType(8)))
        cast = scope.cast(nil.results[0], Nil(), typ, region)
        attrs = {"offset":IntegerAttr(field.offset, 64), "vtable_bytes":IntegerAttr(owner.vtable_size() * 8, 32)}
        attrs["original_type"] = typ.base_typ()
        store = SetFieldOp.create(operands=[value, cast.results[0]], attributes=attrs)
        scope.region.last_block.add_ops([nil, cast, store])


@dataclass
class SelfEntry:
    owner: object

    def available(self):
        return isinstance(self.owner.type(), FatPtr) and self.owner.can_construct()

    def symbol(self):
        return SymbolRefAttr(f"_{self.prefix}_{self.owner.symbol_name()}")

    def finish(self, scope, body, value):
        body.region.last_block.add_op(func.Return(value))
        inputs = [arg.type for arg in body.region.block.args]
        function = func.FuncOp(self.symbol().root_reference.data, (inputs, [value.type]), region=body.region)
        scope.region.last_block.add_op(function)
        scope.comp_unit.toplevel_ops.append(function)
        scope.comp_unit.codegenned.add(self.symbol().root_reference.data)


class SelfAllocation(SelfEntry):
    prefix = "allocate_self"

    def field_region(self, emitter, table, shape, name):
        slot = emitter.offset(table, emitter.width(shape.before((name,))))
        field_shape = shape.below((name,))
        if field_shape.parts[0].parameter is not None and not field_shape.parts[0].minimum:
            # A scalar specialization has no field slot and never uses the stored nil region.
            present = emitter.emit(arith.Cmpi(emitter.width(field_shape), emitter.integer(0), "ne"))
            slot = emitter.emit(arith.Select(present, slot, table))
        return emitter.operation(MaterializeRegionOp, emitter.operation(RegionLoadOp, slot))

    def codegen(self, scope):
        if self.symbol().root_reference.data in scope.comp_unit.codegenned: return
        owner = self.owner
        if not self.available(): return
        body = owner.self_scope(scope)
        descriptor = body.region.block.insert_arg(PTR, 0)
        parameters = ClassParametersOp.create(operands=[descriptor], result_types=[PTR, PTR])
        body.region.block.add_op(parameters)
        body.symbol_table["class_parameterizations"] = parameters.result
        emitter = RegionEmitter(body)
        table = emitter.operation(RegionOutputOp)
        root = emitter.operation(MaterializeRegionOp, emitter.operation(RegionLoadOp, table))
        hidden = []
        shape = RegionShape.of(body.type_env, owner.type()).rooted()
        for region in owner.hidden_virtual_regions():
            path = tuple(owner.region_suffix(region.name).split("."))
            slot = emitter.offset(table, emitter.width(shape.before(path)))
            cell = emitter.operation(RegionLoadOp, slot)
            hidden.append(emitter.operation(MaterializeRegionOp, cell))
        types = [body.get_parameterization(field.declaration.type_param) for field in owner.stored_type_fields()]
        name = StringAttr(owner.symbol_name())
        count = IntegerAttr(len(owner.stored_data_fields()), IntegerType(32))
        value = NewOp.make(types, owner.base_typ(), name, count, "self", owner.type(), root, hidden)
        body.region.block.add_op(value)

        initialize_fields(body, owner, value.result, lambda name: self.field_region(emitter, table, shape, name))
        unwrapped = UnwrapOp.create(operands=[value.result], result_types=[owner.type().base_typ()])
        body.region.block.add_op(unwrapped)
        self.finish(scope, body, unwrapped.results[0])


class SelfDescriptor(SelfEntry):
    prefix = "describe_self"

    def codegen(self, scope):
        if self.symbol().root_reference.data in scope.comp_unit.codegenned: return
        owner = self.owner
        if not self.available(): return
        body = owner.self_scope(scope)
        argument = body.region.block.insert_arg(owner.type().base_typ(), 0)
        value = WrapOp.make(argument, owner.type())
        view = SetOffsetOp.create(operands=[value.results[0]], attributes={"to_typ":owner.type().symbol()})
        body.region.block.add_ops([value, view])
        body.symbol_table["self"] = value.results[0]
        body.type_table["self"] = owner.type()
        self.finish(scope, body, body.get_parameterization(owner.type()))


def describe_self(scope, typ):
    receiver = scope.symbol_table["self"]
    raw = UnwrapOp.create(operands=[receiver], result_types=[typ.base_typ()])
    index = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
    vptr = llvm.ExtractValueOp(index, raw.results[0], PTR)
    owner = scope.get_class(None, typ)
    attrs = {"bound":typ.symbol(), "offset":IntegerAttr(owner.marginal_vtable_size() - 1, IntegerType(32))}
    call = SelfCallOp.create(operands=[vptr.results[0], raw.results[0]], attributes=attrs, result_types=[PTR])
    scope.region.last_block.add_ops([raw, vptr, call])
    return call.results[0]


def receiver_entry(scope, method, needs_output):
    """Publish the entry used by separately compiled subclasses for ret == self."""
    owner = method.defining_class.cls
    body = owner.self_scope(scope)
    signature = method.native_signature()
    block = body.region.block
    for i, typ in enumerate(signature.inputs.data):
        block.insert_arg(typ, i)
    if needs_output:
        previous = project_receiver(body, owner)
    call = func.Call(method.qualified_name(), block.args, signature.outputs.data)
    block.add_op(call)
    if needs_output:
        block.add_op(RestoreOutputRegionFrameOp.make(previous))
    block.add_op(func.Return(call.results[0]))
    name = method.qualified_name() + "$receiver"
    entry = func.FuncOp(name, signature, region=body.region)
    scope.region.last_block.add_op(entry)
    scope.comp_unit.toplevel_ops.append(entry)


def project_receiver(body, owner):
    emitter = RegionEmitter(body)
    typ = owner.type()
    receiver = emitter.emit(WrapOp.make(emitter.block.args[0], typ))
    body.symbol_table["self"] = receiver
    body.type_table["self"] = typ
    concrete = emitter.projected_group(describe_self(body, typ), receiver)
    root = emitter.operation(RegionLoadOp, concrete)
    # A derived receiver can order its fields differently from the defining
    # class. Self construction and direct field writes use different views.
    declared = concrete
    if projectable(body, typ):
        declared = emitter.projected_group(body.get_parameterization(typ), receiver)
    outputs = emitter.table([root, concrete, declared])
    inputs = emitter.operation(RegionInputsOp)
    continuation = emitter.operation(RegionContinuationOp)
    return emitter.operation(RegionInstallOp, outputs, inputs, continuation)


def allocate_self(scope, info, typ):
    owner = scope.get_class(info, typ)
    descriptor = scope.get_parameterization(typ)
    vptr = llvm.LoadOp(descriptor, PTR)
    scope.region.last_block.add_op(vptr)
    layout = RegionResult.for_type(scope.type_env, typ)
    call_frame = RegionCall(info.id, typ, layout.names(scope.type_env, info.id), required=True, layout=layout)
    frame = scope.set_output_region_frame(info, call_frame.names, call=call_frame)
    attrs = {"bound":typ.symbol(), "offset":IntegerAttr(owner.marginal_vtable_size() - 2, IntegerType(32))}
    call = SelfCallOp.create(operands=[vptr.results[0], descriptor], attributes=attrs, result_types=[typ.base_typ()])
    value = WrapOp.make(call.results[0], typ)
    view = SetOffsetOp.create(operands=[value.results[0]], attributes={"to_typ":typ.symbol()})
    scope.region.last_block.add_ops([call, value, view])
    scope.restore_output_region_frame(frame)
    return value.results[0]
