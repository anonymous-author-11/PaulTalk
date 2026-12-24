from xdsl.context import MLContext
from xdsl.ir import OpResult, Attribute, Dialect, TypeAttribute, Block, Region
from xdsl.irdl import (
    IRDLOperation, irdl_op_definition, irdl_attr_definition, operand_def, result_def, attr_def, Operand,
    region_def, Region, VarRegion, var_region_def, VarOperand, var_operand_def, VarResultDef, var_result_def,
    opt_region_def, OptRegionDef, ParametrizedAttribute, ParameterDef, prop_def, opt_prop_def, OptOperandDef,
    opt_operand_def, OptAttributeDef, opt_attr_def, successor_def, Successor, OptResultDef, opt_result_def,
    AttrSizedOperandSegments
)
from xdsl.dialects.builtin import (
    IntegerType, IntegerAttr, IntAttr, NoneAttr, StringAttr, ArrayAttr, Float64Type, FixedBitwidthType,
    SymbolRefAttr, UnitAttr, AnyIntegerAttr, DenseArrayBase, FunctionType, DictionaryAttr, _FloatType,
    SignednessAttr, Signedness
)
from xdsl.dialects import llvm, func, builtin
from xdsl import traits
from xdsl.traits import SymbolOpInterface
from xdsl.printer import Printer
import hi
import math

class RegionStorage:
    pointer = llvm.LLVMPointerType.opaque()
    boundary = llvm.LLVMStructType.from_type_list([pointer, pointer])
    # Handle and destination boundary. Output frames point to these cells.
    cell = llvm.LLVMStructType.from_type_list([pointer, pointer])
    # Private cells add the untagged destination and an allocator-maintained cleanup handle.
    tracked_cell = llvm.LLVMStructType.from_type_list([pointer, pointer, pointer, pointer])
    guard = llvm.LLVMStructType.from_type_list([pointer, pointer, IntegerType(64), IntegerType(64)])

class CoroLayout:
    pointer = llvm.LLVMPointerType.opaque()
    core = llvm.LLVMStructType.from_type_list([pointer, pointer, IntegerType(8), IntegerType(8), pointer])
    copy = llvm.LLVMStructType.from_type_list([pointer, IntegerType(64), IntegerType(64)])
    handle = llvm.LLVMStructType.from_type_list([pointer, pointer])
    context = llvm.LLVMArrayType.from_size_and_type(3, pointer)
    checkpoint = llvm.LLVMStructType.from_type_list([context, copy])
    active = llvm.LLVMStructType.from_type_list([checkpoint, llvm.LLVMArrayType.from_size_and_type(12, pointer)])

    def __init__(self, typ):
        self.typ = typ

    @classmethod
    def make(cls, exchange_type, result_type, arg_types=(), output_count=0):
        cells = llvm.LLVMArrayType.from_size_and_type(output_count, RegionStorage.cell)
        outputs = llvm.LLVMStructType.from_type_list([cells])
        return cls(llvm.LLVMStructType.from_type_list([cls.core, exchange_type, result_type, outputs, *arg_types]))

    @property
    def output_count(self):
        return self.typ.types.data[3].types.data[0].size.data

    @property
    def arg_types(self):
        return self.typ.types.data[4:]

@irdl_op_definition
class PreludeOp(IRDLOperation):
    name = "mid.prelude"

class EffectLayout:
    pointer = llvm.LLVMPointerType.opaque()
    input_type = hi.TypeParameter.make("input", "Coro")
    environment = llvm.LLVMStructType.from_type_list([pointer, pointer, pointer])
    capture = pointer
    binding = llvm.LLVMStructType.from_type_list([pointer] * 6)
    installation = llvm.LLVMStructType.from_type_list([IntegerType(1), pointer, pointer, environment])
    boundary = llvm.LLVMStructType.from_type_list([pointer, pointer, pointer])
    entry = llvm.LLVMStructType.from_type_list([IntegerType(1), pointer, pointer, pointer, IntegerType(64), environment])
    tail = llvm.LLVMStructType.from_type_list([pointer, pointer])

@irdl_op_definition
class TailEntryOp(IRDLOperation):
    name = "mid.tail_entry"
    value: Operand = operand_def()
    method: SymbolRefAttr = attr_def(SymbolRefAttr)
    result: OpResult = result_def()

@irdl_op_definition
class TailResumeOp(IRDLOperation):
    name = "mid.tail_resume"
    body: Operand = operand_def()
    token: Operand = operand_def()

@irdl_op_definition
class CreateCoroOp(IRDLOperation):
    name = "mid.create_coro"
    state: Operand = operand_def()
    region: Operand = operand_def()
    inputs: VarOperand = var_operand_def()
    result: OpResult = result_def(hi.Coro)

    @classmethod
    def make(cls, state, region, typ, inputs):
        return cls.build(operands=[state, region, inputs], result_types=[typ])

@irdl_op_definition
class CoroStartOp(IRDLOperation):
    name = "mid.coro_start"
    func_name: StringAttr = attr_def(StringAttr)
    count: IntegerAttr = attr_def(IntegerAttr)
    scoped = opt_attr_def(UnitAttr)

@irdl_op_definition
class CoroEntryOp(IRDLOperation):
    name = "mid.coro_entry"
    func_name: StringAttr = attr_def(StringAttr)
    arg_types: ArrayAttr = attr_def(ArrayAttr)
    region_frame: UnitAttr | None = opt_attr_def(UnitAttr)
    uses: UnitAttr | None = opt_attr_def(UnitAttr)

    @property
    def schema(self):
        frame = [EffectLayout.pointer] if self.region_frame else []
        return llvm.LLVMStructType.from_type_list([EffectLayout.pointer, *self.arg_types.data, *frame])

@irdl_op_definition
class CoroInputRegionOp(IRDLOperation):
    name = "mid.coro_input_region"
    value: Operand = operand_def()
    index: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, value, index):
        attrs = {"index":IntegerAttr.from_int_and_width(index, 64)}
        return cls.create(operands=[value], attributes=attrs, result_types=[RegionStorage.pointer])

@irdl_op_definition
class EffectsApiOp(IRDLOperation):
    name = "mid.effects_api"

@irdl_op_definition
class EffectInvokeOp(IRDLOperation):
    name = "mid.effect_invoke"
    binding: Operand = operand_def()
    func_name: StringAttr = attr_def(StringAttr)
    cold: UnitAttr | None = opt_attr_def(UnitAttr)
    retained: UnitAttr | None = opt_attr_def(UnitAttr)
    body: Region = region_def()

@irdl_op_definition
class ResourceOp(IRDLOperation):
    name = "mid.resource"
    frame: Operand = operand_def()
    resource: Operand = operand_def()
    func_name: StringAttr = attr_def(StringAttr)
    outputs: IntegerAttr = attr_def(IntegerAttr)
    continuation: IntegerAttr = attr_def(IntegerAttr)
    body: Region = region_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())
    capture: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class CopyHandlerOp(IRDLOperation):
    name = "mid.copy_handler"
    source: Operand = operand_def()
    target: Operand = operand_def()
    typ: Attribute = attr_def(Attribute)

@irdl_op_definition
class EffectFenceOp(IRDLOperation):
    name = "mid.effect_fence"
    value: Operand = operand_def()
    offset: IntegerAttr | None = opt_attr_def(IntegerAttr)
    empty_type: StringAttr | None = opt_attr_def(StringAttr)
    stable_type: UnitAttr | None = opt_attr_def(UnitAttr)
    publish: UnitAttr | None = opt_attr_def(UnitAttr)
    address: OptResultDef = opt_result_def(llvm.LLVMPointerType)

    @classmethod
    def make(cls, value, typ, empty_type=None, stable=False, publish=False):
        offset = 1 if isinstance(typ, (hi.FatPtr, hi.Coro)) else 0 if isinstance(typ, hi.Buffer) else None
        attrs = {} if offset is None else {"offset":IntegerAttr.from_int_and_width(offset, 32)}
        if empty_type is not None: attrs["empty_type"] = empty_type
        if stable and empty_type is not None: attrs["stable_type"] = UnitAttr()
        if publish: attrs["publish"] = UnitAttr()
        results = [llvm.LLVMPointerType.opaque()] if publish else []
        return cls.create(operands=[value], attributes=attrs, result_types=results)

@irdl_op_definition
class MainOp(IRDLOperation):
    name = "mid.main"
    main_name: StringAttr = attr_def(StringAttr)
    body : Region = region_def()
    borrowing: UnitAttr | None = opt_attr_def(UnitAttr)

@irdl_op_definition
class IdentifierOp(IRDLOperation):
    name = "mid.identifier"
    result: OpResult = result_def(hi.Integer(32))

@irdl_op_definition
class DataSizeDefOp(IRDLOperation):
    name = "mid.data_size_def"
    meth_name: StringAttr = attr_def(StringAttr)
    types: ArrayAttr = attr_def(ArrayAttr)

@irdl_op_definition
class TypeDefOp(IRDLOperation):
    name = "mid.typedef"
    class_name: StringAttr = attr_def(StringAttr)
    methods: ArrayAttr = attr_def(ArrayAttr)
    hash_tbl: ArrayAttr = attr_def(ArrayAttr)
    offset_tbl: ArrayAttr = attr_def(ArrayAttr)
    prime: IntegerAttr = attr_def(IntegerAttr)
    hash_id: IntegerAttr = attr_def(IntegerAttr)
    base_typ: TypeAttribute = attr_def(TypeAttribute)
    data_size_fn: StringAttr = attr_def(StringAttr)
    size_fn: StringAttr = attr_def(StringAttr)
    box_fn: StringAttr = attr_def(StringAttr)
    unbox_fn: StringAttr = attr_def(StringAttr)
    match_fn: StringAttr = attr_def(StringAttr)
    project_fn: ArrayAttr = attr_def(ArrayAttr)

@irdl_op_definition
class TypeCompareDefOp(IRDLOperation):
    name = "mid.type_compare_def"
    sym_name: StringAttr = attr_def(StringAttr)
    views: ArrayAttr = attr_def(ArrayAttr)
    storage: DenseArrayBase = attr_def(DenseArrayBase)

@irdl_op_definition
class TypeMatchOp(IRDLOperation):
    name = "mid.type_match"
    source: Operand = operand_def()
    target: Operand = operand_def()
    exact: Operand = operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class TypeValueMatchOp(IRDLOperation):
    name = "mid.type_value_match"
    source: Operand = operand_def()
    target: Operand = operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class TypeRankOp(IRDLOperation):
    name = "mid.type_rank"
    vptr: Operand = operand_def()
    source: Operand = operand_def()
    declared: Operand = operand_def()
    target: Operand = operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class ExternalTypeDefOp(IRDLOperation):
    name = "mid.external_typedef"
    class_name: StringAttr = attr_def(StringAttr)


@irdl_op_definition
class MemCpyOp(IRDLOperation):
    name = "mid.memcpy"
    source: Operand = operand_def()
    dest: Operand = operand_def()
    type: TypeAttribute = attr_def(TypeAttribute)
    no_pad: OptAttributeDef = opt_attr_def(UnitAttr)

    @classmethod
    def make(cls, source, dest, type, no_pad=False):
        attr_dict = {"type":type}
        if no_pad: attr_dict["no_pad"] = UnitAttr()
        return MemCpyOp.create(operands=[source, dest], attributes=attr_dict)





@irdl_op_definition
class PlaceIntoBufferOp(IRDLOperation):
    name = "mid.place_into_buffer"
    fat_ptr: Operand = operand_def()
    buf: Operand = operand_def()

@irdl_op_definition
class FromBufferOp(IRDLOperation):
    name = "mid.from_buffer"
    vptr: Operand = operand_def()
    buf: Operand = operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class LiteralOp(IRDLOperation):
    name = "mid.literal"
    typ: Attribute = attr_def(Attribute)
    value: Attribute = attr_def(Attribute)
    result: OpResult = result_def()

@irdl_op_definition
class AllocateOp(IRDLOperation):
    name = "mid.alloc"
    typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

    @classmethod
    def make(cls, typ):
        return AllocateOp.create(attributes={"typ":typ}, result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class InvariantOp(IRDLOperation):
    name = "mid.invariant"
    ptr: Operand = operand_def()
    result: OpResult = result_def()
    num_bytes: IntegerAttr = attr_def(IntegerAttr)

    @classmethod
    def make(cls, ptr, num_bytes):
        return InvariantOp.create(
            operands=[ptr],
            attributes={"num_bytes":IntegerAttr.from_int_and_width(num_bytes, 64)},
            result_types=[llvm.LLVMPointerType.opaque()]
        )

@irdl_op_definition
class BufferIndexationOp(IRDLOperation):
    name = "mid.buffer_indexation"
    receiver: Operand = operand_def()
    index: Operand = operand_def()
    type_size_arg: Operand = operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class VecLoadOp(IRDLOperation):
    name = "mid.vec_load"
    receiver: Operand = operand_def()
    index: Operand = operand_def()
    elem_typ: TypeAttribute = attr_def(TypeAttribute)
    vec_typ: TypeAttribute = attr_def(TypeAttribute)
    alignment: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def()

    @classmethod
    def make(cls, receiver, index, vec_typ):
        attr_dict = {
            "elem_typ":vec_typ.types.data[0].base_typ(),
            "vec_typ":vec_typ.base_typ(),
            "alignment":IntegerAttr.from_int_and_width(int(hi.type_size(vec_typ.types.data[0].base_typ()) / 8), 64)
        }
        return VecLoadOp.create(operands=[receiver, index], attributes=attr_dict, result_types=[vec_typ])

@irdl_op_definition
class VecStoreOp(IRDLOperation):
    name = "mid.vec_store"
    receiver: Operand = operand_def()
    index: Operand = operand_def()
    vals: Operand = operand_def()
    elem_typ: TypeAttribute = attr_def(TypeAttribute)
    vec_typ: TypeAttribute = attr_def(TypeAttribute)
    alignment: IntegerAttr = attr_def(IntegerAttr)

    @classmethod
    def make(cls, receiver, index, vals, vec_typ):
        attr_dict = {
            "elem_typ":vec_typ.types.data[0].base_typ(),
            "vec_typ":vec_typ.base_typ(),
            "alignment":IntegerAttr.from_int_and_width(int(hi.type_size(vec_typ.types.data[0].base_typ()) / 8), 64)
        }
        return VecStoreOp.create(operands=[receiver, index, vals], attributes=attr_dict)

@irdl_op_definition
class GatherOp(IRDLOperation):
    name = "mid.gather"
    receiver: Operand = operand_def()
    index: Operand = operand_def()
    elem_typ: TypeAttribute = attr_def(TypeAttribute)
    vec_typ: TypeAttribute = attr_def(TypeAttribute)
    idx_typ : TypeAttribute = attr_def(TypeAttribute)
    mask_typ: TypeAttribute = attr_def(TypeAttribute)
    alignment: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def()

    @classmethod
    def make(cls, receiver, index, vec_typ):
        attr_dict = {
            "elem_typ":vec_typ.types.data[0].base_typ(),
            "vec_typ":vec_typ.base_typ(),
            "ptrs_vec":llvm.LLVMArrayType.from_size_and_type(len(vec_typ.types), llvm.LLVMPointerType.opaque()),
            "idx_typ":index.type.base_typ(),
            "mask_typ":builtin.VectorType(IntegerType(1), [len(vec_typ.types)]),
            "alignment":IntegerAttr.from_int_and_width(int(hi.type_size(vec_typ.types.data[0].base_typ()) / 8), 64)
        }
        return GatherOp.create(operands=[receiver, index], attributes=attr_dict, result_types=[vec_typ])


@irdl_op_definition
class ScatterOp(IRDLOperation):
    name = "mid.scatter"
    receiver: Operand = operand_def()
    index: Operand = operand_def()
    vals: Operand = operand_def()
    elem_typ: TypeAttribute = attr_def(TypeAttribute)
    vec_typ: TypeAttribute = attr_def(TypeAttribute)
    idx_typ : TypeAttribute = attr_def(TypeAttribute)
    mask_typ: TypeAttribute = attr_def(TypeAttribute)
    alignment: IntegerAttr = attr_def(IntegerAttr)

    @classmethod
    def make(cls, receiver, index, vals, vec_typ):
        attr_dict = {
            "elem_typ":vec_typ.types.data[0].base_typ(),
            "vec_typ":vec_typ.base_typ(),
            "ptrs_vec":llvm.LLVMArrayType.from_size_and_type(len(vec_typ.types), llvm.LLVMPointerType.opaque()),
            "idx_typ":index.type.base_typ(),
            "mask_typ":builtin.VectorType(IntegerType(1), [len(vec_typ.types)]),
            "alignment":IntegerAttr.from_int_and_width(int(hi.type_size(vec_typ.types.data[0].base_typ()) / 8), 64)
        }
        return ScatterOp.create(operands=[receiver, index, vals], attributes=attr_dict)

@irdl_op_definition
class BufferGetOp(IRDLOperation):
    name = "mid.buffer_get"
    receiver: Operand = operand_def()
    index: Operand = operand_def()
    parameterization: OptOperandDef = opt_operand_def()
    typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

@irdl_op_definition
class BufferSetOp(IRDLOperation):
    name = "mid.buffer_set"
    receiver: Operand = operand_def()
    index: Operand = operand_def()
    value: Operand = operand_def()
    parameterization: OptOperandDef = opt_operand_def()
    typ: TypeAttribute = attr_def(TypeAttribute)

@irdl_op_definition
class BufferCopyOp(IRDLOperation):
    name = "mid.buffer_copy"
    source: Operand = operand_def()
    destination: Operand = operand_def()
    size: Operand = operand_def()

@irdl_op_definition
class BufferCopyRangeOp(IRDLOperation):
    name = "mid.buffer_copy_range"
    destination: Operand = operand_def()
    source: Operand = operand_def()
    source_index: Operand = operand_def()
    destination_index: Operand = operand_def()
    count: Operand = operand_def()
    parameterization: OptOperandDef = opt_operand_def()
    typ: TypeAttribute = attr_def(TypeAttribute)

@irdl_op_definition
class TupleGetOp(IRDLOperation):
    name = "mid.tuple_get"
    receiver: Operand = operand_def()
    index: IntegerAttr = attr_def(IntegerAttr)
    tup_typ: TypeAttribute = attr_def(TypeAttribute)
    elem_typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

    @classmethod
    def make(cls, receiver, index, tup_typ):
        if tup_typ.is_bitvector:
            return BitVectorGetOp.make(receiver, index, tup_typ)
        elem_type = tup_typ.types.data[index]
        attr_dict = {
            "index":IntegerAttr.from_int_and_width(index, 32),
            "tup_typ":tup_typ.base_typ(),
            "elem_typ":elem_type.base_typ()
        }
        return TupleGetOp.create(operands=[receiver], attributes=attr_dict, result_types=[elem_type])

@irdl_op_definition
class TupleSetOp(IRDLOperation):
    name = "mid.tuple_set"
    receiver: Operand = operand_def()
    value: Operand = operand_def()
    index: IntegerAttr = attr_def(IntegerAttr)
    tup_typ: TypeAttribute = attr_def(TypeAttribute)
    elem_typ: TypeAttribute = attr_def(TypeAttribute)

    @classmethod
    def make(cls, receiver, value, index, tup_typ):
        if tup_typ.is_bitvector:
            return BitVectorSetOp.make(receiver, value, index, tup_typ)
        elem_type = tup_typ.types.data[index]
        attr_dict = {
            "index":IntegerAttr.from_int_and_width(index, 32),
            "tup_typ":tup_typ.base_typ(),
            "elem_typ":elem_type.base_typ()
        }
        return TupleSetOp.create(operands=[receiver, value], attributes=attr_dict)

@irdl_op_definition
class BitVectorGetOp(IRDLOperation):
    name = "mid.bitvector_get"
    receiver: Operand = operand_def()
    byte_index: IntegerAttr = attr_def(IntegerAttr)
    bit_index: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def()

    @classmethod
    def make(cls, receiver, index, tup_typ):
        elem_type = tup_typ.types.data[index]
        byte_index = math.floor(index / 8)
        bit_index = index % 8
        attr_dict = {
            "byte_index":IntegerAttr.from_int_and_width(byte_index, 32),
            "bit_index":IntegerAttr.from_int_and_width(bit_index, 32)
        }
        return BitVectorGetOp.create(operands=[receiver], attributes=attr_dict, result_types=[elem_type])

@irdl_op_definition
class BitVectorSetOp(IRDLOperation):
    name = "mid.bitvector_set"
    receiver: Operand = operand_def()
    value: Operand = operand_def()
    byte_index: IntegerAttr = attr_def(IntegerAttr)
    bit_index: IntegerAttr = attr_def(IntegerAttr)

    @classmethod
    def make(cls, receiver, value, index, tup_typ):
        byte_index = math.floor(index / 8)
        bit_index = index % 8
        attr_dict = {
            "byte_index":IntegerAttr.from_int_and_width(byte_index, 32),
            "bit_index":IntegerAttr.from_int_and_width(bit_index, 32)
        }
        return BitVectorSetOp.create(operands=[receiver, value], attributes=attr_dict)

@irdl_op_definition
class CttzOp(IRDLOperation):
    name = "mid.cttz"
    operand : Operand = operand_def()
    tupl_type: TypeAttribute = attr_def(TypeAttribute)
    int_type: TypeAttribute = attr_def(TypeAttribute)
    result : OpResult = result_def()

    @classmethod
    def make(cls, operand, typ):
        width = typ.bitwidth if isinstance(typ, hi.Integer) else len(typ.types.data)
        attr_dict = {"tupl_type":typ.base_typ(), "int_type":IntegerType(width)}
        return CttzOp.create(operands=[operand], attributes=attr_dict, result_types=[hi.Integer.unsigned(width)])

@irdl_op_definition
class CtlzOp(IRDLOperation):
    name = "mid.ctlz"
    operand : Operand = operand_def()
    tupl_type: TypeAttribute = attr_def(TypeAttribute)
    int_type: TypeAttribute = attr_def(TypeAttribute)
    result : OpResult = result_def()

    @classmethod
    def make(cls, operand, typ):
        attr_dict = {"tupl_type":typ.base_typ(), "int_type":IntegerType(len(typ.types.data))}
        return CtlzOp.create(operands=[operand], attributes=attr_dict, result_types=[hi.Integer(32)])

@irdl_op_definition
class BlsrOp(IRDLOperation):
    name = "mid.blsr"
    operand : Operand = operand_def()
    tupl_type: TypeAttribute = attr_def(TypeAttribute)
    int_type: TypeAttribute = attr_def(TypeAttribute)
    result : OpResult = result_def()

    @classmethod
    def make(cls, operand, typ):
        attr_dict = {"tupl_type":typ.base_typ(), "int_type":IntegerType(len(typ.types.data))}
        return BlsrOp.create(operands=[operand], attributes=attr_dict, result_types=[typ])

@irdl_op_definition
class PDLOps(IRDLOperation):
    name = "mid.pdl_ops"

@irdl_op_definition
class AddrOfOp(IRDLOperation):
    name = "mid.addr_of"
    global_name: SymbolRefAttr = attr_def(SymbolRefAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def from_string(cls, string):
        return AddrOfOp.create(attributes={"global_name":SymbolRefAttr(string)}, result_types=[llvm.LLVMPointerType.opaque()])

    @classmethod
    def from_symbol(cls, symbol):
        return AddrOfOp.create(attributes={"global_name":symbol}, result_types=[llvm.LLVMPointerType.opaque()])

    @classmethod
    def from_stringattr(cls, stringattr):
        return AddrOfOp.create(attributes={"global_name":SymbolRefAttr(stringattr.data)}, result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class MallocOp(IRDLOperation):
    name = "mid.malloc"
    region: OptOperandDef = opt_operand_def()
    typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

    @classmethod
    def make(cls, typ, region=None):
        return MallocOp.build(operands=[region], attributes={"typ":typ.base_typ()}, result_types=[typ])

@irdl_op_definition
class CreateRegionOp(IRDLOperation):
    name = "mid.create_region"
    reg_name: StringAttr = attr_def(StringAttr)
    result : OpResult = result_def()

    @classmethod
    def make(cls, name):
        return cls.create(attributes={"reg_name":StringAttr(name)}, result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class RemoveRegionOp(IRDLOperation):
    name = "mid.remove_region"
    operand: Operand = operand_def()
    reg_name: StringAttr = attr_def(StringAttr)

    @classmethod
    def make(cls, name, operand):
        return cls.create(operands=[operand], attributes={"reg_name":StringAttr(name)})

@irdl_op_definition
class RegionOfOp(IRDLOperation):
    name = "mid.region_of"
    fat_ptr: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, fat_ptr):
        return RegionOfOp.create(operands=[fat_ptr], result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class WithRegionOp(IRDLOperation):
    name = "mid.with_region"
    value: Operand = operand_def()
    region: Operand = operand_def(llvm.LLVMPointerType.opaque())
    result: OpResult = result_def()

    @classmethod
    def make(cls, value, region):
        return cls.create(operands=[value, region], result_types=[value.type])

@irdl_op_definition
class RegionOfBufferOp(IRDLOperation):
    name = "mid.region_of_buffer"
    buffer: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, buffer):
        return RegionOfBufferOp.create(operands=[buffer], result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class RegionOfCoroutineOp(IRDLOperation):
    name = "mid.region_of_coroutine"
    coroutine: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, coroutine):
        return RegionOfCoroutineOp.create(operands=[coroutine], result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class CoroutineRegionSlotOp(IRDLOperation):
    name = "mid.coroutine_region_slot"
    coroutine: Operand = operand_def()
    index: IntegerAttr = attr_def(IntegerAttr)
    state_type: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, coroutine, index, state_type):
        index_attr = IntegerAttr.from_int_and_width(index, 32)
        result_type = llvm.LLVMPointerType.opaque()
        attrs = {"index":index_attr, "state_type":state_type}
        return CoroutineRegionSlotOp.create(operands=[coroutine], attributes=attrs, result_types=[result_type])

@irdl_op_definition
class RegionInputOp(IRDLOperation):
    name = "mid.region_input"
    index: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionOutputOp(IRDLOperation):
    name = "mid.region_output"
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionInputCellOp(IRDLOperation):
    name = "mid.region_input_cell"
    group: Operand = operand_def()
    index: Operand = operand_def()
    fallback: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionInputsOp(IRDLOperation):
    name = "mid.region_inputs"
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionContinuationOp(IRDLOperation):
    name = "mid.region_continuation"
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionEmptyOp(IRDLOperation):
    name = "mid.region_empty"
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionSliceOp(IRDLOperation):
    name = "mid.region_slice"
    group: Operand = operand_def()
    index: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionLoadOp(IRDLOperation):
    name = "mid.region_load"
    group: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionViewOp(IRDLOperation):
    name = "mid.region_view"
    group: Operand = operand_def()
    count: Operand = operand_def()
    fallback: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionUniformOp(IRDLOperation):
    name = "mid.region_uniform"
    cell: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionScalarOp(IRDLOperation):
    name = "mid.region_scalar"
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionTableOp(IRDLOperation):
    name = "mid.region_table"
    cells: VarOperand = var_operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionGroupOp(IRDLOperation):
    name = "mid.region_group"
    count: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionInstallOp(IRDLOperation):
    name = "mid.region_install"
    outputs: Operand = operand_def()
    inputs: Operand = operand_def()
    continuation: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionResumeOp(IRDLOperation):
    name = "mid.region_resume"
    saved: Operand = operand_def()
    continuation: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionCaptureOp(IRDLOperation):
    name = "mid.region_capture"
    owner: Operand = operand_def()
    size: Operand = operand_def()
    count: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionCaptureGroupOp(IRDLOperation):
    name = "mid.region_capture_group"
    frame: Operand = operand_def()
    source: Operand = operand_def()
    count: Operand = operand_def()
    offset: Operand = operand_def()
    inputs: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class RegionSizeOp(IRDLOperation):
    name = "mid.region_size"
    parameters: VarOperand = var_operand_def()
    base: IntegerAttr = attr_def(IntegerAttr)
    minimum: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(IntegerType(64))

@irdl_op_definition
class RegionSumOp(IRDLOperation):
    name = "mid.region_sum"
    values: VarOperand = var_operand_def()
    base: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(IntegerType(64))

@irdl_op_definition
class RegionPresentOp(IRDLOperation):
    name = "mid.region_present"
    group: Operand = operand_def()
    count: Operand = operand_def()
    result: OpResult = result_def(IntegerType(64))

@irdl_op_definition
class RegionStoreOp(IRDLOperation):
    name = "mid.region_store"
    target: Operand = operand_def()
    index: Operand = operand_def()
    cell: Operand = operand_def()

@irdl_op_definition
class RegionCopyOp(IRDLOperation):
    name = "mid.region_copy"
    target: Operand = operand_def()
    index: Operand = operand_def()
    source: Operand = operand_def()
    count: Operand = operand_def()

@irdl_op_definition
class RegionFillOp(IRDLOperation):
    name = "mid.region_fill"
    target: Operand = operand_def()
    index: Operand = operand_def()
    cell: Operand = operand_def()
    count: Operand = operand_def()

@irdl_op_definition
class RegionCaptureStoreOp(IRDLOperation):
    name = "mid.region_capture_store"
    frame: Operand = operand_def()
    group: Operand = operand_def()
    index: IntegerAttr = attr_def(IntegerAttr)

@irdl_op_definition
class RegionAdapterOp(IRDLOperation):
    name = "mid.region_adapter"
    sym_name: StringAttr = attr_def(StringAttr)
    function_type: FunctionType = attr_def(FunctionType)
    body: Region = region_def()

@irdl_op_definition
class CoroBindOp(IRDLOperation):
    name = "mid.coro_bind"
    factory: SymbolRefAttr = attr_def(SymbolRefAttr)
    owner: Operand = operand_def()
    start: Operand = operand_def()
    function: Operand = operand_def()
    values: VarOperand = var_operand_def()
    entry: SymbolRefAttr = attr_def(SymbolRefAttr)
    schema: TypeAttribute = attr_def(TypeAttribute)
    function_type: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class CoroNewOp(IRDLOperation):
    name = "mid.coro_new"
    factory: SymbolRefAttr = attr_def(SymbolRefAttr)
    owner: Operand = operand_def()
    function: Operand = operand_def()
    start: Operand = operand_def()
    function_type: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class CoroBindHandlerOp(IRDLOperation):
    name = "mid.coro_bind_handler"
    state: Operand = operand_def()
    binding: Operand = operand_def()
    index: IntegerAttr = attr_def(IntegerAttr)

@irdl_op_definition
class SetOutputRegionFrameOp(IRDLOperation):
    name = "mid.set_output_region_frame"
    entries: VarOperand = var_operand_def()
    previous: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, regions):
        return cls.create(operands=regions, result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class RestoreOutputRegionFrameOp(IRDLOperation):
    name = "mid.restore_output_region_frame"
    previous: Operand = operand_def()

    @classmethod
    def make(cls, previous):
        return RestoreOutputRegionFrameOp.create(operands=[previous])

@irdl_op_definition
class OutputRegionOp(IRDLOperation):
    name = "mid.output_region"
    index: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, index):
        index_attr = IntegerAttr.from_int_and_width(index, 32)
        return OutputRegionOp.create(attributes={"index":index_attr}, result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class OutputRegionSlotOp(IRDLOperation):
    name = "mid.output_region_slot"
    index: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, index):
        index_attr = IntegerAttr.from_int_and_width(index, 32)
        return OutputRegionSlotOp.create(attributes={"index":index_attr}, result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class MaterializeRegionOp(IRDLOperation):
    name = "mid.materialize_region"
    cell: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, cell):
        return MaterializeRegionOp.create(operands=[cell], result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class ResetRegionOp(IRDLOperation):
    name = "mid.reset_region"
    operand : OptOperandDef = opt_operand_def()
    reg_name: StringAttr = attr_def(StringAttr)

    @classmethod
    def make(cls, name, operand=None):
        operands = [operand] if operand else []
        return ResetRegionOp.create(operands=operands, attributes={"reg_name":StringAttr(name)})

@irdl_op_definition
class UtilsAPIOp(IRDLOperation):
    name = "mid.utils_api"

@irdl_op_definition
class CoroCreateOp(IRDLOperation):
    name = "mid.coro_create"
    func: Operand = operand_def()
    region: Operand = operand_def()
    inputs: Operand = operand_def()
    args: VarOperand = var_operand_def()
    result: OpResult = result_def()
    trampoline: SymbolRefAttr = attr_def(SymbolRefAttr)
    state_type: TypeAttribute = attr_def(TypeAttribute)
    continuation_slot: IntegerAttr | None = opt_attr_def(IntegerAttr)
    scoped: UnitAttr | None = opt_attr_def(UnitAttr)

@irdl_op_definition
class CoroCallOp(IRDLOperation):
    name = "mid.coro_call"
    coro: Operand = operand_def()
    value: OptOperandDef = opt_operand_def()
    result: OptResultDef = opt_result_def()
    state_type: TypeAttribute = attr_def(TypeAttribute)

@irdl_op_definition
class CoroYieldOp(IRDLOperation):
    name = "mid.coro_yield"
    value: OptOperandDef = opt_operand_def()
    cold: Attribute = attr_def(IntegerAttr)
    result: OptResultDef = opt_result_def()
    exchange_type: TypeAttribute = attr_def(TypeAttribute)

    @classmethod
    def make(cls, exchange_type, value=None, result_type=None, cold=False):
        operands = [value] if value else []
        result_types = [result_type] if result_type else []
        cold = IntegerAttr.from_int_and_width(int(cold), 1)
        attrs = {"cold":cold, "exchange_type":exchange_type}
        return CoroYieldOp.create(operands=operands, result_types=result_types, attributes=attrs)

@irdl_op_definition
class CoroGetResultOp(IRDLOperation):
    name = "mid.coro_get_result"
    coro: Operand = operand_def()
    result: OpResult = result_def()
    state_type: TypeAttribute = attr_def(TypeAttribute)

@irdl_op_definition
class CoroTrampolineOp(IRDLOperation):
    name = "mid.coro_trampoline"
    func_name: StringAttr = attr_def(StringAttr)
    state_type: TypeAttribute = attr_def(TypeAttribute)
    ret_type: TypeAttribute = attr_def(TypeAttribute)
    return_regions: IntegerAttr = attr_def(IntegerAttr)
    ret_flag: OptAttributeDef = opt_attr_def(StringAttr)
    region_inputs: UnitAttr | None = opt_attr_def(UnitAttr)
    local_cell: UnitAttr | None = opt_attr_def(UnitAttr)

@irdl_op_definition
class SubtypeOp(IRDLOperation):
    name = "mid.subtype"
    subtype_inner: Operand = operand_def()
    tbl_size: Operand = operand_def()
    hash_coef: Operand = operand_def()
    cand_id: Operand = operand_def()
    candidate: Operand = operand_def()
    supertype_tbl: Operand = operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class TypeSizeOp(IRDLOperation):
    name = "mid.type_size"
    parameterization: OptOperandDef = opt_operand_def()
    typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

@irdl_op_definition
class TypeAlignmentOp(IRDLOperation):
    name = "mid.type_alignment"
    typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

@irdl_op_definition
class CreateBufferOp(IRDLOperation):
    name = "mid.create_buffer"
    size: Operand = operand_def()
    parameterization: OptOperandDef = opt_operand_def()
    region: OptOperandDef = opt_operand_def()
    irdl_options = [AttrSizedOperandSegments(as_property=True)]
    region_id: StringAttr = attr_def(StringAttr)
    typ: Attribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

    @classmethod
    def make(cls, size, typ, region_id, parameterization=None, region=None):
        operands = [size, parameterization, region]
        attributes = {"typ":typ.base_typ(), "region_id":StringAttr(region_id or "none")}
        result_types = [llvm.LLVMPointerType.opaque()]
        return CreateBufferOp.build(operands=operands, attributes=attributes, result_types=result_types)

@irdl_op_definition
class CreateTupleOp(IRDLOperation):
    name = "mid.create_tuple"
    values: VarOperand = var_operand_def()
    typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

    @classmethod
    def make(cls, values, typ):
        if typ.vector_like:
            return CreateVectorOp.create(operands=values, attributes={"typ":typ.base_typ()}, result_types=[typ])
        return CreateTupleOp.create(operands=values, attributes={"typ":typ.base_typ()}, result_types=[typ])

@irdl_op_definition
class CreateVectorOp(IRDLOperation):
    name = "mid.create_vector"
    values: VarOperand = var_operand_def()
    typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

@irdl_op_definition
class SplatOp(IRDLOperation):
    name = "mid.splat"
    value: Operand = operand_def()
    lanes: IntegerAttr = attr_def(IntegerAttr)
    val_typ: TypeAttribute = attr_def(TypeAttribute)
    tup_typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

    @classmethod
    def make(cls, value, elem_typ, tup_typ, lanes):
        val_typ = elem_typ.base_typ()
        attr_dict = {"lanes":IntegerAttr.from_int_and_width(lanes, 32), "val_typ":val_typ, "tup_typ":tup_typ.base_typ()}
        return SplatOp.create(operands=[value], attributes=attr_dict, result_types=[tup_typ])

@irdl_op_definition
class RampOp(IRDLOperation):
    name = "mid.ramp"
    value: Operand = operand_def()
    lanes: IntegerAttr = attr_def(IntegerAttr)
    val_typ: TypeAttribute = attr_def(TypeAttribute)
    tup_typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

    @classmethod
    def make(cls, value, elem_typ, tup_typ, lanes):
        val_typ = elem_typ.base_typ()
        step_vec = builtin.DenseIntOrFPElementsAttr.vector_from_list(list(range(lanes)), val_typ)
        attr_dict = {
            "lanes":IntegerAttr.from_int_and_width(lanes, 32),
            "val_typ":val_typ,
            "tup_typ":tup_typ.base_typ(),
            "step_vec":step_vec
        }
        return RampOp.create(operands=[value], attributes=attr_dict, result_types=[tup_typ])

@irdl_op_definition
class MethodCallLike(IRDLOperation):
    name = "mid.method_call_like"
    args: VarOperand = var_operand_def()
    result: OpResult = result_def()
    offset: IntegerAttr = attr_def(IntegerAttr)
    vtable_size: IntegerAttr = attr_def(IntegerAttr)
    vptrs: ArrayAttr = attr_def(ArrayAttr)
    ret_type: TypeAttribute = attr_def(TypeAttribute)
    ret_type_unq: TypeAttribute = attr_def(TypeAttribute)
    handler_call: UnitAttr | None = opt_attr_def(UnitAttr)
    cold: UnitAttr | None = opt_attr_def(UnitAttr)

@irdl_op_definition
class MethodCallOp(MethodCallLike, IRDLOperation):
    name = "mid.method_call"
    parameterizations: Operand = operand_def()
    fat_ptr: Operand = operand_def(hi.FatPtr)
    traits = frozenset()

    def get_fat_ptr(self):
        return self.fat_ptr

    def vptr(self):
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        return llvm.ExtractValueOp(dense_ary, self.fat_ptr, llvm.LLVMPointerType.opaque())

    def adjustment(self, vtable_buffer_size):
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [3])
        return llvm.ExtractValueOp(dense_ary, self.fat_ptr, IntegerType(32))

    def behavior_args(self, ptr):
        return [self.fat_ptr, ptr]

    def method_args(self):
        return [self.fat_ptr, self.fat_ptr, self.parameterizations, *self.args]

    def wrapper_name(self):
        return "behavior_wrapper"

@irdl_op_definition
class ClassMethodCallOp(MethodCallLike, IRDLOperation):
    name = "mid.class_method_call"
    parameterizations: Operand = operand_def()
    class_name: StringAttr = attr_def(StringAttr)
    traits = frozenset()

    def get_fat_ptr(self):
        return None

    def vptr(self):
        return AddrOfOp.from_stringattr(self.class_name)

    def adjustment(self, vtable_buffer_size):
        return llvm.ConstantOp(IntegerAttr.from_int_and_width(vtable_buffer_size, 32), IntegerType(32))

    def behavior_args(self, ptr):
        return [ptr]

    def method_args(self):
        return [self.parameterizations, *self.args]

    def wrapper_name(self):
        return "class_behavior_wrapper"

@irdl_op_definition
class SelfCallOp(IRDLOperation):
    name = "mid.self_call"
    vptr: Operand = operand_def()
    argument: Operand = operand_def()
    bound: StringAttr = attr_def(StringAttr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def()


@irdl_op_definition
class TypeMethodCallOp(ClassMethodCallOp):
    name = "mid.type_method_call"
    descriptor: Operand = operand_def()
    traits = frozenset()

    def vptr(self):
        return llvm.LoadOp(self.descriptor, llvm.LLVMPointerType.opaque())

@irdl_op_definition
class ClassParametersOp(IRDLOperation):
    name = "mid.class_parameters"
    descriptor: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())
    bound: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class ClassParametersArrayOp(IRDLOperation):
    name = "mid.class_parameters_array"
    parameters: VarOperand = var_operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())
    bound: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class ClassContextOp(IRDLOperation):
    # Separate class arguments from value-argument descriptors; bound is the stack list's end, or null for a descriptor-backed list.
    name = "mid.class_context"
    arguments: Operand = operand_def()
    parameters: Operand = operand_def()
    bound: Operand = operand_def()
    called_type: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class TypeLoadOp(IRDLOperation):
    name = "mid.type_load"
    address: Operand = operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class ContextPartOp(IRDLOperation):
    name = "mid.context_part"
    context: Operand = operand_def()
    index: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, context, index):
        attributes = {"index":IntegerAttr(index, IntegerType(32))}
        return cls.create(operands=[context], attributes=attributes, result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class FieldAccessOp(IRDLOperation):
    name = "mid.field_access"
    fat_ptr: Operand = operand_def(hi.FatPtr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    vtable_bytes: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def()

@irdl_op_definition
class GetFieldOp(IRDLOperation):
    name = "mid.get_field"
    fat_ptr: Operand = operand_def(hi.FatPtr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    vtable_bytes: IntegerAttr = attr_def(IntegerAttr)
    original_type: TypeAttribute = attr_def(TypeAttribute)
    assumed_type: OptAttributeDef = opt_attr_def(StringAttr)
    result: OpResult = result_def()

@irdl_op_definition
class GetRegionOp(IRDLOperation):
    name = "mid.get_region"
    fat_ptr: Operand = operand_def(hi.FatPtr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    vtable_bytes: IntegerAttr = attr_def(IntegerAttr)
    region_name: StringAttr = attr_def(StringAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class GetHiddenRegionOp(IRDLOperation):
    name = "mid.get_hidden_region"
    fat_ptr: Operand = operand_def()
    types: ArrayAttr = attr_def(ArrayAttr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

    @classmethod
    def make(cls, fat_ptr, types, offset):
        attributes = {"types":ArrayAttr(types), "offset":IntegerAttr.from_int_and_width(offset, 64)}
        result_types = [llvm.LLVMPointerType.opaque()]
        return GetHiddenRegionOp.create(operands=[fat_ptr], attributes=attributes, result_types=result_types)

@irdl_op_definition
class GetTypeFieldOp(IRDLOperation):
    name = "mid.get_type_field"
    fat_ptr: Operand = operand_def(hi.FatPtr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    vtable_bytes: IntegerAttr = attr_def(IntegerAttr)
    result: OpResult = result_def()

@irdl_op_definition
class SetFieldOp(IRDLOperation):
    name = "mid.set_field"
    fat_ptr: Operand = operand_def(hi.FatPtr)
    value: Operand = operand_def()
    offset: IntegerAttr = attr_def(IntegerAttr)
    vtable_bytes: IntegerAttr = attr_def(IntegerAttr)
    original_type: TypeAttribute = attr_def(TypeAttribute)

@irdl_op_definition
class ParameterizationsArrayOp(IRDLOperation):
    name = "mid.parameterizations_array"
    parameterizations: VarOperand = var_operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class CaptureTypesOp(IRDLOperation):
    name = "mid.capture_types"
    region: OptOperandDef = opt_operand_def()
    values: VarOperand = var_operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())
    irdl_options = [AttrSizedOperandSegments(as_property=True)]

@irdl_op_definition
class ParameterizationIndexationOp(IRDLOperation):
    name = "mid.parameterization_indexation"
    parameterization: Operand = operand_def()
    indices: ArrayAttr = attr_def(ArrayAttr)
    result: OpResult = result_def()

@irdl_op_definition
class AccessorDefOp(IRDLOperation):
    name = "mid.accessor_def"
    meth_name: StringAttr = attr_def(StringAttr)
    getter_name: StringAttr = attr_def(StringAttr)
    setter_name: StringAttr = attr_def(StringAttr)

@irdl_op_definition
class TypeAccessorDefOp(IRDLOperation):
    name = "mid.type_accessor_def"
    meth_name: StringAttr = attr_def(StringAttr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    id_hierarchy: OptAttributeDef = opt_attr_def(ArrayAttr)
    name_hierarchy: OptAttributeDef = opt_attr_def(ArrayAttr)
    region_counts: OptAttributeDef = opt_attr_def(ArrayAttr)

@irdl_op_definition
class GetterDefOp(IRDLOperation):
    name = "mid.getter_def"
    meth_name: StringAttr = attr_def(StringAttr)
    types: ArrayAttr = attr_def(ArrayAttr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    original_type: TypeAttribute = attr_def(TypeAttribute)
    specialized_name: StringAttr = attr_def(StringAttr)
    parameterization: OptAttributeDef = opt_attr_def(StringAttr)
    box: OptAttributeDef = opt_attr_def(UnitAttr)

    @classmethod
    def make(cls, meth_name, types, offset, original_type, specialized_type, parameterization):
        
        attr_dict = {
            "meth_name":meth_name,
            "types":ArrayAttr(types),
            "offset":IntegerAttr.from_int_and_width(offset, 64),
            "original_type":original_type.base_typ(),
            "specialized_name":specialized_type.symbol()
        }
        if parameterization: attr_dict["parameterization"] = parameterization
        if isinstance(original_type, hi.TypeParameter):
            attr_dict["box"] = UnitAttr()
        return GetterDefOp.create(attributes=attr_dict)

@irdl_op_definition
class SetterDefOp(IRDLOperation):
    name = "mid.setter_def"
    meth_name: StringAttr = attr_def(StringAttr)
    types: ArrayAttr = attr_def(ArrayAttr)
    offset: IntegerAttr = attr_def(IntegerAttr)
    original_type: TypeAttribute = attr_def(TypeAttribute)
    specialized_name: StringAttr = attr_def(StringAttr)
    parameterization: OptAttributeDef = opt_attr_def(StringAttr)
    unbox: OptAttributeDef = opt_attr_def(UnitAttr)

    @classmethod
    def make(cls, meth_name, types, offset, original_type, specialized_type, parameterization):
        
        attr_dict = {
            "meth_name":meth_name,
            "types":ArrayAttr(types),
            "offset":IntegerAttr.from_int_and_width(offset, 64),
            "original_type":original_type.base_typ(),
            "specialized_name":specialized_type.symbol()
        }
        if parameterization: attr_dict["parameterization"] = parameterization
        if isinstance(original_type, hi.TypeParameter):
            attr_dict["unbox"] = UnitAttr()
        return SetterDefOp.create(attributes=attr_dict)

@irdl_op_definition
class StoreBoolBufferOp(IRDLOperation):
    name = "mid.store_bool_buffer"
    tupl: Operand = operand_def()
    dest: Operand = operand_def()
    tupl_type: TypeAttribute = attr_def(TypeAttribute)
    byte_tupl_type: TypeAttribute = attr_def(TypeAttribute)

    @classmethod
    def make(cls, tupl, dest, tupl_type):
        byte_tupl_type = hi.Tuple.make([hi.Integer(8) for t in tupl_type.types.data])
        attr_dict = {
            "tupl_type":tupl_type.base_typ(),
            "byte_tupl_type":byte_tupl_type.base_typ()
        }
        return StoreBoolBufferOp.create(operands=[tupl, dest], attributes=attr_dict)

@irdl_op_definition
class DataSizeOp(IRDLOperation):
    name = "mid.data_size"
    parameterization: Operand = operand_def()
    result: OpResult = result_def()

    @classmethod
    def make(cls, parameterization):
        return DataSizeOp.create(operands=[parameterization], result_types=[llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])])

@irdl_op_definition
class SizeOp(IRDLOperation):
    name = "mid.size"
    parameterization: Operand = operand_def()
    result: OpResult = result_def()

    @classmethod
    def make(cls, parameterization):
        return SizeOp.create(operands=[parameterization], result_types=[llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])])

@irdl_op_definition
class ParameterizationOp(IRDLOperation):
    name = "mid.parameterization"
    args: VarOperand = var_operand_def()
    name_hierarchy: ArrayAttr = attr_def(ArrayAttr)
    id_hierarchy: ArrayAttr = attr_def(ArrayAttr)
    region_counts: ArrayAttr = attr_def(ArrayAttr)
    result: OpResult = result_def()

    @classmethod
    def make(cls, operands, id_hierarchy, name_hierarchy, region_counts):
        if not isinstance(id_hierarchy, ArrayAttr):
            raise Exception(id_hierarchy)
        attr_dict = {"id_hierarchy":id_hierarchy, "name_hierarchy":name_hierarchy, "region_counts":region_counts}
        return ParameterizationOp.create(operands=operands, attributes=attr_dict, result_types=[llvm.LLVMPointerType.opaque()])

@irdl_op_definition
class TypeCacheOp(IRDLOperation):
    name = "mid.type_cache"
    values: VarOperand = var_operand_def()
    cache: StringAttr = attr_def(StringAttr)
    result: OpResult = result_def()

@irdl_op_definition
class NewOp(IRDLOperation):
    name = "mid.new"
    region: OptOperandDef = opt_operand_def()
    parameterizations: VarOperand = var_operand_def()
    hidden_regions: VarOperand = var_operand_def()
    irdl_options = [AttrSizedOperandSegments(as_property=True)]
    typ: TypeAttribute = attr_def(TypeAttribute)
    class_name: Attribute = attr_def(StringAttr)
    num_data_fields: IntegerAttr = attr_def(IntegerAttr)
    region_id: StringAttr = attr_def(StringAttr)
    has_type_fields: OptAttributeDef = opt_attr_def(UnitAttr)
    result: OpResult = result_def()

    @classmethod
    def make(cls, parameterizations, typ, class_name, num_data_fields, region_id, result_type, region=None, hidden_regions=()):
        if not region_id: region_id = "none"
        attr_dict = {"typ":typ, "class_name":class_name, "num_data_fields":num_data_fields, "region_id":StringAttr(region_id)}
        if parameterizations: attr_dict["has_type_fields"] = UnitAttr()
        return NewOp.build(operands=[region, parameterizations, hidden_regions], attributes=attr_dict, result_types=[result_type])

@irdl_op_definition
class BoxDefOp(IRDLOperation):
    name = "mid.box_def"
    meth_name: StringAttr = attr_def(StringAttr)
    typ: TypeAttribute = attr_def(TypeAttribute)

    @classmethod
    def make(cls, meth_name, typ):
        attrs = {"meth_name":StringAttr(meth_name), "typ":typ.base_typ()}
        return BoxDefOp.create(attributes=attrs)

@irdl_op_definition
class BoxUnionDefOp(IRDLOperation):
    name = "mid.box_union_def"
    meth_name: StringAttr = attr_def(StringAttr)

    @classmethod
    def make(cls, meth_name):
        return BoxUnionDefOp.create(attributes={"meth_name":StringAttr(meth_name)})

@irdl_op_definition
class UnboxDefOp(IRDLOperation):
    name = "mid.unbox_def"
    meth_name: StringAttr = attr_def(StringAttr)

    @classmethod
    def make(cls, meth_name):
        return UnboxDefOp.create(attributes={"meth_name":StringAttr(meth_name)})

@irdl_op_definition
class ReferOp(IRDLOperation):
    name = "mid.refer"
    value: Operand = operand_def()
    typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

@irdl_op_definition
class SetOffsetOp(IRDLOperation):
    name = "mid.set_offset"
    union: Operand = operand_def()
    to_typ: SymbolRefAttr = attr_def(SymbolRefAttr)

@irdl_op_definition
class AnointTrampolineOp(IRDLOperation):
    name = "mid.anoint_trampoline"
    tramp: Operand = operand_def()

@irdl_op_definition
class TrampolineOp(IRDLOperation):
    name = "mid.trampoline"
    function: Operand = operand_def()
    context: Operand = operand_def()
    region: OptOperandDef = opt_operand_def()
    result: OpResult = result_def(llvm.LLVMPointerType.opaque())

@irdl_op_definition
class TypIDOp(IRDLOperation):
    name = "mid.typid"
    result: OpResult = result_def()
    typ_name: Attribute = attr_def(StringAttr)

@irdl_op_definition
class GetFlagOp(IRDLOperation):
    name = "mid.getflag"
    ptr: Operand = operand_def()
    struct_typ: TypeAttribute = attr_def(TypeAttribute)
    result: OpResult = result_def()

@irdl_op_definition
class SetFlagOp(IRDLOperation):
    name = "mid.setflag"
    ptr: Operand = operand_def()
    new_flag: OptOperandDef = opt_operand_def()
    struct_typ: TypeAttribute = attr_def(TypeAttribute)
    typ_name: OptAttributeDef = opt_attr_def(StringAttr)

@irdl_op_definition
class CheckFlagOp(IRDLOperation):
    name = "mid.checkflag"
    ptr: Operand = operand_def()
    parameterization: OptOperandDef = opt_operand_def()
    typ_name: Attribute = attr_def(StringAttr)
    result: OpResult = result_def()
    neg: OptAttributeDef = opt_attr_def(UnitAttr)
    may_be_nil: OptAttributeDef = opt_attr_def(UnitAttr)

    @classmethod
    def present(cls, ptr):
        attrs = {"typ_name": StringAttr("nil_typ"), "neg": UnitAttr()}
        return cls.create(operands=[ptr], attributes=attrs, result_types=[hi.Integer(1)])

    @classmethod
    def make(cls, ptr, lhs_type, rhs_type, parameterization=None):
        # A concrete Buffer contains the native address. Its null value is the
        # FFI failure sentinel; the address of a live buffer is never a type tag.
        if isinstance(lhs_type, hi.Buffer) and lhs_type == rhs_type: return cls.present(ptr)
        attr_dict = {"typ_name":rhs_type.symbol()}
        if isinstance(lhs_type, (hi.Union, hi.TypeParameter, hi.Any)):
            attr_dict["may_be_nil"] = UnitAttr()
        operands = [ptr, parameterization] if parameterization else [ptr]
        return CheckFlagOp.create(operands=operands, attributes=attr_dict, result_types=[hi.Integer(1)])

@irdl_op_definition
class AssignOp(IRDLOperation):
    name = "mid.assign"
    target: Operand = operand_def()
    value: Operand = operand_def()
    typ: Attribute = attr_def(Attribute)

    @classmethod
    def make(cls, target, value, typ):
        return AssignOp.create(operands=[target, value], attributes={"typ":typ.base_typ()})

@irdl_op_definition
class PrintfDeclOp(IRDLOperation):
    name = "mid.printf_decl"

@irdl_op_definition
class GlobalStrOp(IRDLOperation):
    name = "mid.globalstr"
    sym_name: StringAttr = attr_def(StringAttr)
    str_type: TypeAttribute = attr_def(TypeAttribute)
    value: Attribute = attr_def(Attribute)

@irdl_op_definition
class PrintOp(IRDLOperation):
    name = "mid.print"
    value: Operand = operand_def()
    typ: Attribute = attr_def(Attribute)
    result: OpResult = result_def(IntegerType)

@irdl_op_definition
class PrintFOp(IRDLOperation):
    name = "mid.printf"
    fmt_ptr: Operand = operand_def()
    msg: Operand = operand_def()
    result: OpResult = result_def(IntegerType)

@irdl_op_definition
class ArithmeticOp(IRDLOperation):
    name = "mid.arithmetic"
    lhs : Operand = operand_def(IntegerType)
    rhs : Operand = operand_def(IntegerType)
    result : OpResult = result_def(IntegerType)
    op : StringAttr = attr_def(StringAttr)

    @classmethod
    def make(cls, op, lhs, rhs):
        return ArithmeticOp.create(operands=[lhs, rhs], attributes={"op":StringAttr(op)}, result_types=[lhs.type])

@irdl_op_definition
class ComparisonOp(IRDLOperation):
    name = "mid.comparison"
    lhs : Operand = operand_def(IntegerType)
    rhs : Operand = operand_def(IntegerType)
    result : OpResult = result_def(IntegerType(1))
    op : StringAttr = attr_def(StringAttr)

    @classmethod
    def make(cls, lhs, rhs, op):
        if isinstance(op, str): op = StringAttr(op)
        return ComparisonOp.create(operands=[lhs, rhs], attributes={"op":op}, result_types=[IntegerType(1)])

@irdl_op_definition
class WhileOp(IRDLOperation):
    name = "mid.while"
    before_region: Region = region_def()
    loop_region: Region = region_def()
    traits = frozenset([traits.NoTerminator()])

@irdl_op_definition
class IfOp(IRDLOperation):
    name = "mid.if"
    condition: Operand = operand_def()
    then_region: Region = region_def()
    else_region: OptRegionDef = opt_region_def()

@irdl_op_definition
class ReturnOp(IRDLOperation):
    name = "mid.return"
    value: OptOperandDef = opt_operand_def()

@irdl_op_definition
class BreakOp(IRDLOperation):
    name = "mid.break"
    to: Successor = successor_def()

@irdl_op_definition
class ContinueOp(IRDLOperation):
    name = "mid.continue"
    to: Successor = successor_def()

@irdl_op_definition
class FunctionDefOp(IRDLOperation):
    name = "mid.func"
    args_types: ArrayAttr[TypeAttribute] = attr_def(ArrayAttr[TypeAttribute])
    result_type: TypeAttribute = attr_def(TypeAttribute)
    yield_type: TypeAttribute = attr_def(TypeAttribute)
    func_name: StringAttr = attr_def(StringAttr)
    type_context: UnitAttr = opt_attr_def(UnitAttr)
    body: Region = region_def()

@irdl_op_definition
class FunctionCallOp(IRDLOperation):
    name = "mid.call"
    func_name: StringAttr = attr_def(StringAttr)
    args: VarOperand = var_operand_def()
    results: VarResultDef = var_result_def()
    ret_type: Attribute = attr_def(Attribute)

@irdl_op_definition
class FPtrCallOp(IRDLOperation):
    name = "mid.fptr_call"
    fptr: Operand = operand_def()
    args: VarOperand = var_operand_def()
    results: VarResultDef = var_result_def()
    ret_type: Attribute = attr_def(Attribute)

@irdl_op_definition
class NextOp(IRDLOperation):
    name = "mid.next"
    operand: Operand = operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class SetupExceptionOp(IRDLOperation):
    name = "mid.setup_exception"
    argc : Operand = operand_def()
    argv : Operand = operand_def()

@irdl_op_definition
class GlobalFptrOp(IRDLOperation):
    name = "mid.global_fptr"
    global_name: StringAttr = attr_def(StringAttr)

@irdl_op_definition
class BoxOp(IRDLOperation):
    name = "mid.box"
    operand: Operand = operand_def()
    region: OptOperandDef = opt_operand_def()
    result: OpResult = result_def()
    from_typ: TypeAttribute = attr_def(TypeAttribute)
    to_typ: TypeAttribute = attr_def(TypeAttribute)
    from_typ_name: StringAttr = attr_def(StringAttr)
    to_typ_name: StringAttr = attr_def(StringAttr)
    from_typ_size: IntegerAttr = attr_def(IntegerAttr)
    traits = frozenset()

    @classmethod
    def receiver(cls, value, typ):
        attributes = {
            "from_typ":typ.base_typ(), "to_typ":hi.Any().base_typ(),
            "from_typ_name":typ.symbol(), "to_typ_name":typ.symbol(),
            "from_typ_size":IntegerAttr.from_int_and_width(hi.type_size(typ), 32),
        }
        return cls.build(operands=[value, None], attributes=attributes, result_types=[hi.Any()])

@irdl_op_definition
class UnboxOp(IRDLOperation):
    name = "mid.unbox"
    operand: Operand = operand_def()
    result: OpResult = result_def()
    from_typ: TypeAttribute = attr_def(TypeAttribute)
    to_typ: TypeAttribute = attr_def(TypeAttribute)
    from_typ_name: StringAttr = attr_def(StringAttr)
    to_typ_name: StringAttr = attr_def(StringAttr)
    to_typ_size: IntegerAttr = attr_def(IntegerAttr)
    traits = frozenset()

    @classmethod
    def exact(cls, value, typ):
        attrs = {
            "from_typ":hi.Any().base_typ(), "to_typ":typ.base_typ(),
            "from_typ_name":hi.Any().symbol(), "to_typ_name":typ.symbol(),
            "to_typ_size":IntegerAttr.from_int_and_width(hi.type_size(typ), 32),
        }
        return cls.create(operands=[value], attributes=attrs, result_types=[typ])


@irdl_op_definition
class BoundUnionOp(IRDLOperation):
    name = "mid.bound_union"
    value: Operand = operand_def()
    parameterization: Operand = operand_def()
    result: OpResult = result_def()
    typ: TypeAttribute = attr_def(TypeAttribute)

@irdl_op_definition
class ToFatPtrOp(IRDLOperation):
    name = "mid.to_fat_ptr"
    operand: Operand = operand_def()
    result: OpResult = result_def()
    from_typ: TypeAttribute = attr_def(TypeAttribute)
    to_typ: TypeAttribute = attr_def(TypeAttribute)
    from_typ_name: StringAttr = attr_def(StringAttr)
    to_typ_name: StringAttr = attr_def(StringAttr)
    traits = frozenset()

@irdl_op_definition
class UnionizeOp(IRDLOperation):
    name = "mid.unionize"
    operand: Operand = operand_def()
    region: OptOperandDef = opt_operand_def()
    result: OpResult = result_def()
    from_typ: TypeAttribute = attr_def(TypeAttribute)
    to_typ: TypeAttribute = attr_def(TypeAttribute)
    from_typ_name: StringAttr = attr_def(StringAttr)
    to_typ_name: StringAttr = attr_def(StringAttr)
    traits = frozenset()

    @classmethod
    def make(cls, operand, from_typ, to_typ, region=None):
        attr_dict = {
            "from_typ":from_typ.base_typ(),"to_typ":to_typ.base_typ(),"from_typ_name":from_typ.symbol(), "to_typ_name":to_typ.symbol()
        }
        return UnionizeOp.build(operands=[operand, region], attributes=attr_dict, result_types=[to_typ])

@irdl_op_definition
class ReUnionizeOp(IRDLOperation):
    name = "mid.reunionize"
    operand: Operand = operand_def()
    result: OpResult = result_def()
    from_typ: TypeAttribute = attr_def(TypeAttribute)
    to_typ: TypeAttribute = attr_def(TypeAttribute)
    from_typ_name: StringAttr = attr_def(StringAttr)
    to_typ_name: StringAttr = attr_def(StringAttr)
    traits = frozenset()

@irdl_op_definition
class NarrowOp(IRDLOperation):
    name = "mid.narrow"
    operand: Operand = operand_def()
    result: OpResult = result_def()
    from_typ: TypeAttribute = attr_def(TypeAttribute)
    to_typ: TypeAttribute = attr_def(TypeAttribute)
    from_typ_name: StringAttr = attr_def(StringAttr)
    to_typ_name: StringAttr = attr_def(StringAttr)
    region: OptRegionDef = opt_region_def()
    traits = frozenset()

    @classmethod
    def make(cls, operand, from_typ, to_typ):
        attr_dict = {
            "from_typ":from_typ.base_typ(),"to_typ":to_typ.base_typ(),"from_typ_name":from_typ.symbol(), "to_typ_name":to_typ.symbol()
        }
        return NarrowOp.create(operands=[operand], attributes=attr_dict, result_types=[to_typ]) 

@irdl_op_definition
class TruncateIntOp(IRDLOperation):
    name = "mid.truncate_int"
    operand: Operand = operand_def()
    result: OpResult = result_def()
    from_typ: TypeAttribute = attr_def(TypeAttribute)
    to_typ: TypeAttribute = attr_def(TypeAttribute)
    from_typ_name: StringAttr = attr_def(StringAttr)
    to_typ_name: StringAttr = attr_def(StringAttr)
    traits = frozenset()

@irdl_op_definition
class WrapOp(IRDLOperation):
    name = "mid.wrap"
    operand: Operand = operand_def()
    result: OpResult = result_def()

    @classmethod
    def make(cls, operand, result_type=llvm.LLVMPointerType.opaque()):
        return WrapOp.create(operands=[operand], result_types=[result_type])

@irdl_op_definition
class UnwrapOp(IRDLOperation):
    name = "mid.unwrap"
    operand: Operand = operand_def()
    result: OpResult = result_def()

@irdl_op_definition
class IntrinsicOp(IRDLOperation):
    name = "mid.intrinsic"
    call_name: StringAttr = attr_def(StringAttr)
    num_args: IntegerAttr = attr_def(IntegerAttr)
    args: VarOperand = var_operand_def()
    result: OpResult = result_def()

    @classmethod
    def make(cls, call_name, result_type, args):
        return IntrinsicOp.create(
            operands=args,
            attributes={"call_name":StringAttr("llvm."+call_name), "num_args":IntegerAttr.from_int_and_width(len(args), 32)},
            result_types=[result_type])

@irdl_op_definition
class GlobalOp(llvm.GlobalOp, IRDLOperation):
    name = "mid.global"
    traits = frozenset([SymbolOpInterface()])

@irdl_op_definition
class AddressOfOp(llvm.AddressOfOp, IRDLOperation):
    name = "mid.addressof"
    traits = frozenset([])

MID_OPERATIONS = [
    MainOp,
    IdentifierOp,
    LiteralOp,
    AssignOp,
    PrintfDeclOp,
    PrintOp,
    PrintFOp,
    GlobalStrOp,
    ComparisonOp,
    ArithmeticOp,
    WhileOp,
    IfOp,
    ReturnOp,
    FunctionCallOp,
    FunctionDefOp,
    PreludeOp,
    EffectsApiOp,
    EffectInvokeOp,
    ResourceOp,
    CopyHandlerOp,
    EffectFenceOp,
    CreateCoroOp,
    CoroStartOp,
    CoroEntryOp,
    CoroInputRegionOp,
    AllocateOp,
    MallocOp,
    SetFlagOp,
    CheckFlagOp,
    GetFlagOp,
    NewOp,
    TypeDefOp,
    TypeCompareDefOp,
    TypeMatchOp,
    TypeValueMatchOp,
    TypeRankOp,
    MethodCallOp,
    TailEntryOp,
    TailResumeOp,
    ClassMethodCallOp,
    TypeMethodCallOp,
    SelfCallOp,
    ClassParametersOp,
    ClassParametersArrayOp,
    ClassContextOp,
    TypeLoadOp,
    ContextPartOp,
    FieldAccessOp,
    GetFieldOp,
    GetRegionOp,
    GetHiddenRegionOp,
    GetTypeFieldOp,
    SetFieldOp,
    WrapOp,
    UnwrapOp,
    BoxOp,
    UnboxOp,
    BoundUnionOp,
    UnionizeOp,
    NarrowOp,
    ToFatPtrOp,
    ReferOp,
    UtilsAPIOp,
    RegionOfOp,
    WithRegionOp,
    RegionOfBufferOp,
    RegionOfCoroutineOp,
    CoroutineRegionSlotOp,
    SetOutputRegionFrameOp,
    RegionInputOp,
    RegionOutputOp,
    RegionInputCellOp,
    RegionInputsOp,
    RegionContinuationOp,
    RegionEmptyOp,
    RegionSliceOp,
    RegionLoadOp,
    RegionViewOp,
    RegionUniformOp,
    RegionScalarOp,
    RegionTableOp,
    RegionGroupOp,
    RegionInstallOp,
    RegionResumeOp,
    RegionCaptureOp,
    RegionCaptureGroupOp,
    RegionSizeOp,
    RegionSumOp,
    RegionPresentOp,
    RegionStoreOp,
    RegionCopyOp,
    RegionFillOp,
    RegionCaptureStoreOp,
    RegionAdapterOp,
    CoroBindOp,
    CoroNewOp,
    CoroBindHandlerOp,
    RestoreOutputRegionFrameOp,
    OutputRegionOp,
    OutputRegionSlotOp,
    MaterializeRegionOp,
    CoroCreateOp,
    CoroYieldOp,
    CoroCallOp,
    CoroGetResultOp,
    CoroTrampolineOp,
    AddrOfOp,
    NextOp,
    IntrinsicOp,
    CreateBufferOp,
    CreateTupleOp,
    CreateVectorOp,
    BufferIndexationOp,
    BufferSetOp,
    BufferCopyOp,
    BufferCopyRangeOp,
    TupleGetOp,
    TupleSetOp,
    InvariantOp,
    SetupExceptionOp,
    PDLOps,
    GlobalOp,
    AddressOfOp,
    TypeAccessorDefOp,
    GetterDefOp,
    SetOffsetOp,
    FPtrCallOp,
    ExternalTypeDefOp,
    PlaceIntoBufferOp,
    FromBufferOp,
    MemCpyOp,
    GlobalFptrOp,
    SubtypeOp,
    ParameterizationOp,
    TypeCacheOp,
    CaptureTypesOp,
    TrampolineOp,
]
Mid = Dialect("mid", MID_OPERATIONS, [])
