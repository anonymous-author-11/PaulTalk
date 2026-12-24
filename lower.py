
from xdsl.context import MLContext
from xdsl.pattern_rewriter import (
    RewritePattern,
    PatternRewriter,
    PatternRewriteWalker,
    GreedyRewritePatternApplier,
    op_type_rewrite_pattern,
    TypeConversionPattern,
    attr_type_rewrite_pattern
)
from typing import List
from xdsl.dialects import llvm, arith, memref, pdl
from xdsl.dialects.experimental.math import FPowIOp, IPowIOp, PowFOp
from xdsl.traits import SymbolTable, is_side_effect_free
from xdsl.dialects.builtin import (
    ModuleOp,
    IntegerAttr,
    StringAttr,
    BytesAttr,
    SymbolRefAttr,
    IntegerType,
    FunctionType,
    DenseArrayBase,
    MemRefType,
    ArrayAttr,
    UnregisteredAttr
)
from xdsl.ir.core import SSAValue, OpResult, Block, Region
from xdsl.irdl import IRDLOperation
from xdsl.passes import ModulePass
import hi
import mid
from hi import *
from mid import *
from xdsl.dialects import scf, func, builtin, cf, memref, vector
from xdsl.printer import Printer
from utils import builtin_types, vtable_buffer_size
from itertools import chain
from type_codegen import LowerTypeComparison
import random

TBAATagAttr = UnregisteredAttr.with_name_and_type("llvm.tbaa_tag", False)

def tbaa_type(name, parent):
    return f'#llvm.tbaa_type_desc<id = "{name}", members = {{<{parent}, 0>}}>'

def tbaa_tag(typ):
    tag = f"base_type = {typ}, access_type = {typ}, offset = 0"
    return ArrayAttr([TBAATagAttr("llvm.tbaa_tag", False, False, tag)])

# These parent nodes must match the runtime .ll files structurally, including zero offsets.
DATA_TBAA_TYPE = tbaa_type("data memory", '#llvm.tbaa_root<id = "coroutine memory">')
PUBLISHED_TBAA_TYPE = tbaa_type("published memory", DATA_TBAA_TYPE)
PROGRAM_TBAA_TYPE = tbaa_type("program", PUBLISHED_TBAA_TYPE)
PROGRAM_TBAA = tbaa_tag(PROGRAM_TBAA_TYPE)
FIELD_TBAA = tbaa_tag(tbaa_type("object fields", PROGRAM_TBAA_TYPE))
BUFFER_HEADER_TBAA = tbaa_tag(tbaa_type("PaulTalk buffer header", PROGRAM_TBAA_TYPE))
BUFFER_PAYLOAD_TBAA = tbaa_tag(tbaa_type("PaulTalk buffer payload", PROGRAM_TBAA_TYPE))
HANDLER_TBAA = tbaa_tag(tbaa_type("handler values", '#llvm.tbaa_root<id = "coroutine memory">'))
REGION_TBAA = tbaa_tag(tbaa_type("region handle", tbaa_type("private", PUBLISHED_TBAA_TYPE)))

def get_parent_module(op):
    parent = op.parent_op()
    while parent:
        if isinstance(parent, ModuleOp): break
        parent = parent.parent_op()
    return parent

def random_letters(n):
    return "".join(random.choices('abcdefghijklmnopqrstuvwxyz', k=n))

def region_value(region):
    if region: return [], region
    null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
    return [null], null.results[0]

def allocation_call(region, size):
    if not region:
        call = llvm.CallOp("bump_malloc", size, return_type=llvm.LLVMPointerType.opaque())
        call.properties["operandSegmentSizes"] = DenseArrayBase.from_list(IntegerType(32), [1, 0])
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        return call
    call = llvm.CallOp("Allocate", region, size, return_type=llvm.LLVMPointerType.opaque())
    call.properties["operandSegmentSizes"] = DenseArrayBase.from_list(IntegerType(32), [2, 0])
    call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
    return call

def layout_field_address(data_ptr, types, offset):
    current_offset = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 64), IntegerType(64))
    zero = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 64), IntegerType(64))
    ops = [current_offset, zero]

    for i, typ in enumerate(types):
        if isinstance(typ, IntegerAttr):
            gep = llvm.GEPOp(data_ptr, [typ.value.data], pointee_type=llvm.LLVMPointerType.opaque())
            load = llvm.CallOp("invariant_load", gep.results[0], return_type=llvm.LLVMPointerType.opaque())
            size_align = SizeOp.make(load.results[0])
            dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
            size = llvm.ExtractValueOp(dense_ary, size_align.results[0], IntegerType(64))
            dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
            alignment = llvm.ExtractValueOp(dense_ary, size_align.results[0], IntegerType(64))
            ops.extend([gep, load, size_align, size, alignment])
        else:
            size = TypeSizeOp.create(attributes={"typ":typ}, result_types=[IntegerType(64)])
            alignment = TypeAlignmentOp.create(attributes={"typ":typ}, result_types=[IntegerType(64)])
            ops.extend([size, alignment])
        if i == offset: break
        rem = arith.RemUI(current_offset.results[0], alignment.results[0])
        cmp_rem = mid.ComparisonOp.make(zero.results[0], rem.results[0], "EQ")
        high_end_pad = mid.ArithmeticOp.make("SUB", alignment.results[0], rem.results[0])
        padding = arith.Select(cmp_rem.results[0], zero.results[0], high_end_pad.results[0])
        padded_size = mid.ArithmeticOp.make("ADD", size.results[0], padding.results[0])
        current_offset = mid.ArithmeticOp.make("ADD", current_offset.results[0], padded_size.results[0])
        ops.extend([rem, cmp_rem, high_end_pad, padding, padded_size, current_offset])

    rem_final = arith.RemUI(current_offset.results[0], alignment.results[0])
    cmp_rem_final = mid.ComparisonOp.make(rem_final.results[0], zero.results[0], "EQ")
    high_pad_final = mid.ArithmeticOp.make("SUB", alignment.results[0], rem_final.results[0])
    padding_final = arith.Select(cmp_rem_final.results[0], zero.results[0], high_pad_final.results[0])
    final_size = mid.ArithmeticOp.make("ADD", current_offset.results[0], padding_final.results[0])
    field_gep = llvm.GEPOp.from_mixed_indices(data_ptr, [final_size.results[0]], pointee_type=IntegerType(8))
    ops.extend([rem_final, cmp_rem_final, high_pad_final, padding_final, final_size, field_gep])
    return ops, field_gep

class LowerHi(ModulePass):
    name = "lower-hi"

    def __init__(self):
        self.context = MLContext()
        self.context.load_dialect(llvm.LLVM)

    def apply(self, ctx: MLContext, op: ModuleOp) -> None:
        patterns = [
            LowerReabstract(), LowerTupleCast(), LowerCast(), LowerIntToFloat(),
            LowerWidenInt(), LowerArithmetic(), LowerLogical(), LowerComparison(),
        ]
        walker = PatternRewriteWalker(GreedyRewritePatternApplier(patterns), apply_recursively=True)
        walker.rewrite_module(op)

class LowerBufferCopy(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: BufferSetOp, rewriter: PatternRewriter):
        view = op.value.owner
        source = view
        if isinstance(view, ToFatPtrOp):
            if view.from_typ_name != StringAttr("any_typ") or view.to_typ_name != view.from_typ_name: return
            if len(view.result.uses) != 1: return
            source = view.operand.owner
        if not isinstance(source, BufferGetOp) or len(source.result.uses) != 1: return
        if source.parameterization is None or op.parameterization is None: return
        if source.typ != op.typ or source.parent_block() is not op.parent_block(): return
        start = source
        if source.parameterization is not op.parameterization:
            first = source.parameterization.owner
            second = op.parameterization.owner
            if not isinstance(first, GetTypeFieldOp) or not isinstance(second, GetTypeFieldOp): return
            if first.attributes != second.attributes or first.operands != second.operands: return
            if first.parent_block() is not op.parent_block() or second.parent_block() is not op.parent_block(): return
            start = first
        if not self.read_only_between(start, op): return

        size = SizeOp.make(source.parameterization)
        index = DenseArrayBase.from_list(IntegerType(64), [0])
        width = llvm.ExtractValueOp(index, size.results[0], IntegerType(64))
        ptr = llvm.LLVMPointerType.opaque()
        old = BufferIndexationOp.create(operands=[source.receiver, source.index, width.results[0]], result_types=[ptr])
        new = BufferIndexationOp.create(operands=[op.receiver, op.index, width.results[0]], result_types=[ptr])
        copy = BufferCopyOp.create(operands=[old.result, new.result, width.results[0]])
        # Capture the source address at the read, and preserve overlap semantics at the write.
        rewriter.insert_op_before([size, width, old], source)
        rewriter.replace_matched_op([new, copy])
        if view is not source: rewriter.erase_op(view)
        rewriter.erase_op(source)

    def read_only_between(self, first, last):
        fresh = set()
        current = first
        while current is not None and current is not last:
            if isinstance(current, (AllocateOp, WrapOp, ParameterizationsArrayOp)): fresh.update(current.results)
            elif not self.read_only(current, fresh): return False
            current = current.next_op
        return current is last

    def read_only(self, op, fresh):
        if isinstance(op, llvm.StoreOp):
            if op.volatile_ or op.ordering and op.ordering.value.data: return False
            return op.ptr in fresh
        types = (
            BufferGetOp, GetFieldOp, GetTypeFieldOp, ToFatPtrOp, UnwrapOp, AddrOfOp, ParameterizationOp,
            arith.ExtSIOp, arith.ExtUIOp, arith.TruncIOp,
        )
        return isinstance(op, types) or is_side_effect_free(op)

class LowerTypes(ModulePass):
    name = "lower-types"

    def __init__(self):
        self.context = MLContext()
        self.context.load_dialect(llvm.LLVM)

    def apply(self, ctx: MLContext, op: ModuleOp) -> None:
        patterns = [
            LowerInteger(), LowerBool(), LowerFloat(), LowerNil(), LowerFatPtr(), LowerAny(), LowerReifiedType(),
            LowerTuple(), LowerTypeParam(), LowerCoroutine(), LowerCoro(), LowerFunction(), LowerBuffer(),
            LowerUnion(), LowerIntersection(),
        ]
        walker = PatternRewriteWalker(GreedyRewritePatternApplier(patterns), apply_recursively=True)
        walker.rewrite_module(op)

class LowerControlFlow(ModulePass):
    name = "lower-control-flow"

    def __init__(self):
        self.context = MLContext()
        self.context.load_dialect(llvm.LLVM)

    def apply(self, ctx: MLContext, op: ModuleOp) -> None:
        patterns = [
            LowerBufferCopy(),
            LowerEffectInvoke(),
            LowerResource(),
            LowerMain(),
            LowerIf(),
            LowerWhile(),
            LowerLoopTransfer(),
            LowerMethodCall(),
        ]
        applier = GreedyRewritePatternApplier(patterns)
        walker = PatternRewriteWalker(applier, apply_recursively=True)
        walker.rewrite_module(op)

class LowerMid(ModulePass):
    name = "lower-mid"

    def __init__(self):
        self.context = MLContext()
        self.context.load_dialect(llvm.LLVM)

    def apply(self, ctx: MLContext, op: ModuleOp) -> None:
        patterns = [
            LowerUnionize(),
            LowerReUnionize(),
            LowerEffectsApi(),
            LowerCopyHandler(),
            LowerEffectFence(),
            LowerCreateCoro(),
            LowerCoroStart(),
            LowerCoroEntry(),
            LowerCoroInputRegion(),
            LowerTypeAccessorDef(),
            LowerGetRegion(),
            LowerRegionOfBuffer(),
            LowerRegionOfCoroutine(),
            LowerCoroutineRegionSlot(),
            LowerCoroTrampoline(),
            LowerCoroCreate(),
            LowerCoroCall(),
            LowerCoroYield(),
            LowerCoroGetResult(),
            LowerCheckFlag(),
            LowerParameterization(),
            LowerTypeComparison(),
            LowerPrint(),
            LowerLiteral(),
            LowerBoxDef(),
            LowerBoxUnionDef(),
            LowerNew(),
            LowerUnboxDef(),
            #LowerDataSize(),
            #LowerSize(),
            #LowerParameterizationIndexation(),
            #LowerParameterizationsArray(),
            #LowerGlobalFptr(),
            #LowerSetFlag(),
            #LowerBox(),
            #LowerFromBuffer()
            #LowerCall(),
            #LowerFPtrCall(),
            #LowerNarrow(),
            #LowerPlaceIntoBuffer(),
            #LowerCreateTuple(),
            #LowerPrelude(),
            #LowerPrintfDecl(),
            #LowerPrintF(),
            #LowerUnbox(),
            #LowerToFatPtr(),
            #LowerTypID(),
            #LowerRefer(),
            #LowerFieldAccess(),
            #LowerSetOffset(),
            #LowerMalloc(),
            #LowerAssign(),
            #LowerMemCpy(),
            #LowerIntrinsic(),
            #LowerBufferIndexation(),
            #LowerUnwrap(),
            #LowerComparison(),
            #LowerArithmetic(),
            #LowerLogical(),
            #LowerGlobalStr(),
            #LowerExternalTypeDef(),
            #LowerNext(),
            #LowerTypeSize(),
            #LowerGetFlag(),
            #LowerInvariant(),
            #LowerAnointTrampoline(),
            #LowerSetupException(),
            #LowerSubtype(),
            #LowerAddrOf(),
            #LowerWrap(),
            #LowerAllocate()
        ]
        applier = GreedyRewritePatternApplier(patterns)
        walker = PatternRewriteWalker(applier, apply_recursively=True)
        walker.rewrite_module(op)

def debug_code(op):
    pass

class LowerInteger(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Integer):
        return llvm.LLVMPointerType.opaque()

class LowerBool(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Bool):
        return llvm.LLVMPointerType.opaque()

class LowerFloat(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Float):
        return llvm.LLVMPointerType.opaque()

class LowerNil(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Nil):
        return llvm.LLVMPointerType.opaque()

class LowerFatPtr(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: FatPtr):
        return llvm.LLVMPointerType.opaque()

class LowerAny(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Any):
        return llvm.LLVMPointerType.opaque()

class LowerTypeParam(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: TypeParameter):
        return llvm.LLVMPointerType.opaque()

class LowerReifiedType(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: ReifiedType):
        return llvm.LLVMPointerType.opaque()

class LowerTuple(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Tuple):
        return llvm.LLVMPointerType.opaque()

class LowerCoro(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Coro):
        return llvm.LLVMPointerType.opaque()

class LowerCoroutine(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Coroutine):
        return llvm.LLVMPointerType.opaque()

class LowerFunction(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Function):
        return llvm.LLVMPointerType.opaque()

class LowerBuffer(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Buffer):
        return llvm.LLVMPointerType.opaque()

class LowerUnion(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Union):
        return llvm.LLVMPointerType.opaque()

class LowerIntersection(TypeConversionPattern):
    @attr_type_rewrite_pattern
    def convert_type(self, typ: Intersection):
        return llvm.LLVMPointerType.opaque()

class LowerCast(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CastOp, rewriter: PatternRewriter):
        if op.setup:
            value = op.setup.block.last_op.results[0]
            rewriter.inline_block_before_matched_op(op.setup.block)
            cast = CastOp.make(value, value.type, op.to_typ, op.region)
            if op.output_region_map is not None: cast.attributes["output_region_map"] = op.output_region_map
            rewriter.replace_matched_op(cast)
            return
        to_typ = op.to_typ
        from_typ = op.from_typ
        operand = op.operand
        attr_dict = {
            "from_typ":from_typ.base_typ(),"to_typ":to_typ.base_typ(),"from_typ_name":from_typ.symbol(), "to_typ_name":to_typ.symbol()
        }

        if isinstance(to_typ, (Integer, Float, Union)) and self.convert_union(op, rewriter): return

        reference_member = isinstance(from_typ, Union) and isinstance(to_typ, FatPtr) and to_typ in from_typ.types
        should_box = needs_boxing(from_typ, to_typ) and not reference_member
        union_reference = isinstance(from_typ, FatPtr) and isinstance(to_typ, Union)
        should_unbox = isinstance(from_typ, (TypeParameter, Any, FatPtr)) and not boxed_type(to_typ) and not union_reference
        
        if should_box:
            if isinstance(to_typ, Union): attr_dict["to_typ_name"] = Any().symbol()
            attr_dict["from_typ_size"] = IntegerAttr.from_int_and_width(type_size(from_typ), 32)
            box_op = BoxOp.build(operands=[operand, op.region], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(box_op)
            return
        if isinstance(from_typ, TypeParameter) and isinstance(op.source_bound, Integer) and isinstance(to_typ, (Integer, Union)):
            unbox = UnboxOp.exact(operand, op.source_bound)
            widen = CastOp.make(unbox.results[0], op.source_bound, to_typ)
            rewriter.replace_matched_op([unbox, widen])
            return
        if should_unbox:
            attr_dict["to_typ_size"] = IntegerAttr.from_int_and_width(type_size(to_typ), 32)
            unbox_op = UnboxOp.create(operands=[operand], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(unbox_op)
            return 
        
        if function_needs_reabstraction(from_typ, to_typ):
            reabstract_op = ReabstractOp.make(operand, from_typ, to_typ, op.region, op.output_region_map)
            rewriter.replace_matched_op(reabstract_op)
            return
        
        if isinstance(to_typ, (FatPtr, TypeParameter, Coro, Any)):
            to_fat_ptr_op = ToFatPtrOp.create(operands=[operand], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(to_fat_ptr_op)
            return 

        same_type = from_typ.base_typ() == to_typ.base_typ()
        from_union = isinstance(from_typ, Union) or isinstance(from_typ, TypeParameter)
        to_union = isinstance(to_typ, Union)

        if same_type:
            cast_op = builtin.UnrealizedConversionCastOp.create(operands=[operand], result_types=[to_typ])
            rewriter.replace_matched_op(cast_op)
            return 

        is_tuple_cast = isinstance(from_typ, Tuple) and isinstance(to_typ, Tuple)
        if is_tuple_cast:
            tuple_cast_op = TupleCastOp.make(operand, from_typ, to_typ, op.region)
            rewriter.replace_matched_op(tuple_cast_op)
            return 
        
        if (from_union or isinstance(from_typ, (FatPtr, Coro))) and to_union:
            reunionize_op = ReUnionizeOp.create(operands=[operand], attributes=attr_dict, result_types=[to_typ])
            rewriter.replace_matched_op(reunionize_op)
            return 

        if from_union:
            narrow_op = NarrowOp.make(operand, from_typ, to_typ)
            rewriter.replace_matched_op(narrow_op)
            return 

        if to_union:
            region = op.region if from_typ == Nil() else None
            unionize_op = UnionizeOp.make(operand, from_typ, to_typ, region)
            rewriter.replace_matched_op(unionize_op)
            return 

        from_integer = isinstance(from_typ, Integer)
        to_integer = isinstance(to_typ, Integer)

        if isinstance(from_typ, Buffer) and to_typ == Nil():
            cast = builtin.UnrealizedConversionCastOp.create(operands=[operand], result_types=[to_typ])
            rewriter.replace_matched_op(cast)
            return

        if from_integer and to_integer and to_typ.bitwidth == from_typ.bitwidth:
            cast = builtin.UnrealizedConversionCastOp.create(operands=[operand], result_types=[to_typ])
            rewriter.replace_matched_op(cast)
            return

        if from_integer and to_integer and to_typ.bitwidth < from_typ.bitwidth:
            truncate_op = TruncateIntOp.create(operands=[operand], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(truncate_op)
            return

        if from_integer and to_integer and to_typ.bitwidth > from_typ.bitwidth:
            attr_dict = {"from_typ":op.from_typ, "to_typ":op.to_typ}
            widen_op = WidenIntOp.create(operands=[operand], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(widen_op)
            return 

        if from_integer and isinstance(to_typ, Function):
            address = UnwrapOp.create(operands=[operand], result_types=[from_typ.base_typ()])
            pointer = llvm.IntToPtrOp(address.results[0])
            function = WrapOp.make(pointer.results[0], to_typ)
            rewriter.replace_matched_op([address, pointer, function])
            return

        if isinstance(from_typ, Float) and isinstance(to_typ, Float):
            number = UnwrapOp.create(operands=[operand], result_types=[from_typ.base_typ()])
            convert = arith.ExtFOp if from_typ.bitwidth < to_typ.bitwidth else arith.TruncFOp
            cast = convert(number.results[0], to_typ.base_typ())
            rewriter.replace_matched_op([number, cast, WrapOp.make(cast.results[0], to_typ)])
            return

        if from_integer and isinstance(to_typ, Float):
            attr_dict = {"from_typ":op.from_typ, "to_typ":op.to_typ}
            to_float_op = IntToFloatOp.create(operands=[operand], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(to_float_op)
            return 

        raise Exception(f"cast from {from_typ} to {to_typ} not accounted for")

    @staticmethod
    def numeric_target(source, target):
        if not isinstance(target, Union): return None
        if not isinstance(source, (Integer, Float)) or source in target.types.data: return None
        numbers = [typ for typ in target.types.data if type(typ) is type(source)]
        if isinstance(source, Integer): numbers = [typ for typ in numbers if typ.signedness == source.signedness]
        wider = [typ for typ in numbers if typ.bitwidth > source.bitwidth]
        return min(wider, key=lambda typ: typ.bitwidth, default=None)

    def convert_union(self, op, rewriter):
        member = nullable_tuple(op.to_typ)
        if member is not None and self.convert_tuple_member(op, member, rewriter): return True
        target = self.numeric_target(op.from_typ, op.to_typ)
        if target is not None:
            converted = CastOp.make(op.operand, op.from_typ, target)
            boxed = CastOp.make(converted.results[0], target, op.to_typ, op.region)
            rewriter.replace_matched_op([converted, boxed])
            return True
        if not isinstance(op.from_typ, Union): return False
        if isinstance(op.to_typ, (Integer, Float)):
            sources = list(op.from_typ.types.data)
            if any(type(typ) is not type(op.to_typ) for typ in sources): return False
            if isinstance(op.to_typ, Integer) and any(typ.signedness != op.to_typ.signedness for typ in sources): return False
            if any(typ.bitwidth > op.to_typ.bitwidth for typ in sources): return False
            value = NarrowOp.make(op.operand, op.from_typ, sources.pop(0))
            result = CastOp.make(value.results[0], value.results[0].type, op.to_typ)
            ops = [value, result]
        else:
            sources = [typ for typ in op.from_typ.types.data if self.numeric_target(typ, op.to_typ) is not None]
            if not sources: return False
            attrs = {"from_typ":op.from_typ.base_typ(), "to_typ":op.to_typ.base_typ()}
            attrs.update(from_typ_name=op.from_typ.symbol(), to_typ_name=op.to_typ.symbol())
            result = ReUnionizeOp.create(operands=[op.operand], attributes=attrs, result_types=[op.to_typ])
            ops = [result]
        for source in sources:
            value = NarrowOp.make(op.operand, op.from_typ, source)
            converted = CastOp.make(value.results[0], source, op.to_typ, op.region)
            check = CheckFlagOp.make(op.operand, op.from_typ, source)
            flag = UnwrapOp.create(operands=[check.results[0]], result_types=[IntegerType(1)])
            result = arith.Select(flag.results[0], converted.results[0], result.results[0])
            ops.extend([value, converted, check, flag, result])
        rewriter.replace_matched_op(ops)
        return True

    def convert_tuple_member(self, op, member, rewriter):
        source = op.from_typ
        if isinstance(source, Tuple) and source != member:
            value = CastOp.make(op.operand, source, member, op.region)
            union = UnionizeOp.make(value.result, member, op.to_typ)
            rewriter.replace_matched_op([value, union])
            return True
        item = nullable_tuple(source)
        if item is None or item == member: return False
        check = CheckFlagOp.make(op.operand, source, Nil())
        flag = UnwrapOp.create(operands=[check.result], result_types=[IntegerType(1)])
        empty = NarrowOp.make(op.operand, source, Nil())
        nil = UnionizeOp.make(empty.result, Nil(), op.to_typ)
        value = NarrowOp.make(op.operand, source, item)
        widened = CastOp.make(value.result, item, member, op.region)
        full = UnionizeOp.make(widened.result, member, op.to_typ)
        branch = scf.If(flag, [op.to_typ], [empty, nil, scf.Yield(nil)], [value, widened, full, scf.Yield(full)])
        rewriter.replace_matched_op([check, flag, branch])
        return True

class LowerWidenInt(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: hi.WidenIntOp, rewriter: PatternRewriter):
        alloca = AllocateOp.make(op.to_typ.base_typ())
        unwrapped = UnwrapOp.create(operands=[op.operand], result_types=[op.from_typ.base_typ()])
        op_map = {Signedness.SIGNED:arith.ExtSIOp, Signedness.UNSIGNED:arith.ExtUIOp}
        extend_op = op_map[op.from_typ.signedness.data]
        extended = extend_op(unwrapped.results[0], op.to_typ.base_typ())
        store = llvm.StoreOp(extended.results[0], alloca.results[0])
        rewriter.inline_block_after_matched_op(Block([unwrapped, extended, store]))
        rewriter.replace_matched_op(alloca)

class LowerIntToFloat(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: hi.IntToFloatOp, rewriter: PatternRewriter):
        alloca = AllocateOp.make(op.to_typ.base_typ())
        unwrapped = UnwrapOp.create(operands=[op.operand], result_types=[op.from_typ.base_typ()])
        op_map = {Signedness.SIGNED:arith.SIToFPOp, Signedness.UNSIGNED:arith.UIToFPOp}
        cast_op = op_map[op.from_typ.signedness.data]
        cast = cast_op(unwrapped.results[0], op.to_typ.base_typ())
        store = llvm.StoreOp(cast.results[0], alloca.results[0])
        rewriter.inline_block_after_matched_op(Block([unwrapped, cast, store]))
        rewriter.replace_matched_op(alloca)

class LowerReabstract(RewritePattern):
    def constant_function(self, op):
        operand = op.operand
        point = op
        readers = (ReabstractOp, ReferOp, llvm.LoadOp)
        while isinstance(operand.owner, ReferOp):
            if any(not isinstance(use.operation, readers) for use in operand.uses): return None
            point = operand.owner
            operand = point.value
        if isinstance(operand.owner, WrapOp):
            if any(not isinstance(use.operation, readers) for use in operand.uses): return None
            value = operand.owner.operand.owner
            return value.global_name if isinstance(value, AddrOfOp) else None
        if not isinstance(operand.owner, AllocateOp): return None
        stores = []
        for use in operand.uses:
            user = use.operation
            if isinstance(user, llvm.StoreOp) and user.ptr is operand: stores.append(user)
            elif not isinstance(user, readers): return None
        if len(stores) != 1: return None
        store = stores[0]
        if store.parent_block() is not point.parent_block(): return None
        if not isinstance(store.value.owner, AddrOfOp): return None
        current = store.next_op
        while current is not None and current is not point: current = current.next_op
        return store.value.owner.global_name if current is point else None

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ReabstractOp, rewriter: PatternRewriter):

        from_typ = op.from_typ
        to_typ = op.to_typ
        operand = op.operand
        target = self.constant_function(op)

        attr_dict = {
            "from_typ":from_typ.base_typ(),"to_typ":to_typ.base_typ(),"from_typ_name":from_typ.symbol(), "to_typ_name":to_typ.symbol()
        }
        wrapper_name = random_letters(10)
        f_block = Block([])

        has_return = to_typ.return_type != Nothing()
        ret_type = [to_typ.return_type.base_typ()] if has_return else []
        
        args = [f_block.insert_arg(t.base_typ(), i) for (i,t) in enumerate(to_typ.param_types.data)]
        wraps = [WrapOp.make(arg, to_typ.param_types.data[i]) for (i, arg) in enumerate(args)]
        casts = [CastOp.make(wraps[i].results[0], to_typ.param_types.data[i], from_typ.param_types.data[i]) for (i, arg) in enumerate(args)]
        unwraps = [UnwrapOp.create(operands=[casts[i].results[0]], result_types=[from_typ.param_types.data[i].base_typ()]) for (i, arg) in enumerate(args)]
        attr_dict = {"ret_type":from_typ.return_type.base_typ() if has_return else llvm.LLVMVoidType()}
        result_types = [] if not has_return else [from_typ.return_type]
        if target is None:
            fptr = f_block.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        else:
            address = AddrOfOp.from_symbol(target)
            f_block.add_op(address)
            fptr = address.results[0]
        operands = [fptr, *[x.results[0] for x in unwraps]]
        call = FPtrCallOp.create(operands=operands, attributes=attr_dict, result_types=result_types)
        frame = None
        output_regions = []
        if op.output_region_map:
            output_regions = [OutputRegionSlotOp.make(index) for index in op.output_region_map.as_tuple()]
            frame = SetOutputRegionFrameOp.make([region.results[0] for region in output_regions])
        f_block.add_ops([*wraps, *casts, *unwraps, *output_regions])
        if frame: f_block.add_op(frame)
        f_block.add_op(call)
        if has_return:
            cast = CastOp.make(call.results[0], from_typ.return_type, to_typ.return_type)
            unwrap = UnwrapOp.create(operands=[cast.results[0]], result_types=[to_typ.return_type.base_typ()])
            f_block.add_ops([cast, unwrap])
        if frame: f_block.add_op(RestoreOutputRegionFrameOp.make(frame.results[0]))
        f_block.add_op(func.Return(unwrap.results[0]) if has_return else func.Return())
        f_body = Region([f_block])
        value_attrs = [DictionaryAttr({}) for _ in to_typ.param_types.data]
        arg_attrs = value_attrs if target is not None else [DictionaryAttr({"llvm.nest":UnitAttr()}), *value_attrs]
        dict_ary = ArrayAttr(arg_attrs)
        inputs = [t.base_typ() for t in to_typ.param_types.data]
        func_def = func.FuncOp(wrapper_name, FunctionType.from_lists(inputs, ret_type), f_body, arg_attrs=dict_ary)
        top_level = get_parent_module(op)
        rewriter.insert_op_before(func_def, top_level.body.block.first_op)

        wrapper = AddrOfOp.from_string(wrapper_name)
        setup = [wrapper]
        result = wrapper.results[0]
        if target is None:
            fptr = llvm.LoadOp(operand, llvm.LLVMPointerType.opaque())
            operands = [wrapper.results[0], fptr.results[0], op.region]
            trampoline = TrampolineOp.build(operands=operands, result_types=[llvm.LLVMPointerType.opaque()])
            setup.extend([fptr, trampoline])
            result = trampoline.result
        alloca = AllocateOp.make(llvm.LLVMPointerType.opaque())
        store = llvm.StoreOp(result, alloca.results[0])
        
        rewriter.inline_block_before_matched_op(Block(setup))
        rewriter.inline_block_after_matched_op(Block([store]))
        rewriter.replace_matched_op(alloca)

class LowerTupleCast(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TupleCastOp, rewriter: PatternRewriter):
        to_typ = op.to_typ
        from_typ = op.from_typ
        dest = AllocateOp.make(to_typ.base_typ())
        ops = [dest]
        for i, (source, target) in enumerate(zip(from_typ.types, to_typ.types, strict=True)):
            item = TupleGetOp.make(op.operand, i, from_typ)
            cast = CastOp.make(item.result, source, target, op.region)
            store = TupleSetOp.make(dest.result, cast.result, i, to_typ)
            ops.extend([item, cast, store])
        rewriter.replace_matched_op(ops, [dest.result])

arithmetic_map = {
    (Signedness.SIGNED, "ADD", Signedness.SIGNED):arith.Addi,
    (Signedness.SIGNED, "SUB", Signedness.SIGNED): arith.Subi,
    (Signedness.SIGNED, "MUL", Signedness.SIGNED): arith.Muli,
    (Signedness.UNSIGNED, "ADD", Signedness.UNSIGNED):arith.Addi,
    (Signedness.UNSIGNED, "SUB", Signedness.UNSIGNED): arith.Subi,
    (Signedness.UNSIGNED, "MUL", Signedness.UNSIGNED): arith.Muli,
    (Signedness.SIGNED, "DIV", Signedness.SIGNED): arith.DivSI,
    (Signedness.SIGNED, "MOD", Signedness.SIGNED):arith.RemSI,
    (Signedness.UNSIGNED, "DIV", Signedness.UNSIGNED): arith.DivUI,
    (Signedness.UNSIGNED, "MOD", Signedness.UNSIGNED):arith.RemUI,
    (Signedness.SIGNED, "LSHIFT", Signedness.SIGNED):arith.ShLI,
    (Signedness.UNSIGNED, "LSHIFT", Signedness.UNSIGNED):arith.ShLI,
    (Signedness.SIGNED, "RSHIFT", Signedness.SIGNED):arith.ShRSI,
    (Signedness.UNSIGNED, "RSHIFT", Signedness.UNSIGNED):arith.ShRUI,
    (Signedness.SIGNED, "bit_and", Signedness.SIGNED):arith.AndI,
    (Signedness.SIGNED, "bit_or", Signedness.SIGNED):arith.OrI,
    (Signedness.SIGNED, "bit_xor", Signedness.SIGNED):arith.XOrI,
    (Signedness.UNSIGNED, "bit_and", Signedness.UNSIGNED):arith.AndI,
    (Signedness.UNSIGNED, "bit_or", Signedness.UNSIGNED):arith.OrI,
    (Signedness.UNSIGNED, "bit_xor", Signedness.UNSIGNED):arith.XOrI,
    "ADD":arith.Addf,
    "SUB":arith.Subf,
    "MUL":arith.Mulf,
    "DIV":arith.Divf
}

def signed_width(typ: Integer) -> int:
    return typ.bitwidth + int(typ.signedness.data == Signedness.UNSIGNED)


class PowerEmitter:
    def __init__(self, rewriter: PatternRewriter):
        self.rewriter = rewriter

    def emit(self, operation) -> SSAValue:
        self.rewriter.insert_op_before_matched_op(operation)
        return operation.result

    def extend(self, value: SSAValue, typ: Integer, width: int) -> SSAValue:
        if typ.bitwidth == width: return value
        extend = arith.ExtSIOp if typ.signedness.data == Signedness.SIGNED else arith.ExtUIOp
        return self.emit(extend(value, IntegerType(width)))

    def product(self, base: SSAValue, n: int) -> SSAValue:
        integer = isinstance(base.type, IntegerType)
        if n == 0:
            one = IntegerAttr(1, base.type) if integer else builtin.FloatAttr(1.0, base.type)
            return self.emit(arith.Constant(one))
        if n == 1: return base
        mul = arith.Muli if integer else arith.Mulf
        half = self.product(base, n // 2)
        square = self.emit(mul(half, half))
        return self.emit(mul(square, base)) if n % 2 else square

    def power(self, op: hi.ArithmeticOp, base: SSAValue, exponent: SSAValue) -> SSAValue:
        left, right = op.lhs_type, op.rhs_type
        if isinstance(right, Float): return self.emit(PowFOp(base, exponent))
        source = op.rhs.owner
        if isinstance(source, LiteralOp) and source.value.value.data >= 0:
            return self.product(base, source.value.value.data)
        if isinstance(left, Float):
            n = self.extend(exponent, right, max(32, signed_width(right)))
            return self.emit(FPowIOp(base, n))
        # math.ipowi interprets both operands as signed and requires a common type.
        width = max(signed_width(left), signed_width(right))
        x = self.extend(base, left, width)
        n = self.extend(exponent, right, width)
        value = self.emit(IPowIOp(x, n))
        if width == left.bitwidth: return value
        return self.emit(arith.TruncIOp(value, base.type))


class LowerArithmetic(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: hi.ArithmeticOp, rewriter: PatternRewriter):
        lhs = UnwrapOp.create(operands=[op.lhs], result_types=[op.lhs_type.base_typ()])
        rhs = UnwrapOp.create(operands=[op.rhs], result_types=[op.rhs_type.base_typ()])
        rewriter.inline_block_before_matched_op(Block([lhs, rhs]))

        if op.op.data == "POW":
            value = PowerEmitter(rewriter).power(op, lhs.result, rhs.result)
            rewriter.replace_matched_op(WrapOp.make(value))
            return

        lhs_type = op.lhs_type
        rhs_type = op.rhs_type

        if isinstance(op.lhs_type, Tuple) and isinstance(op.rhs_type, Tuple):
            lhs_type = lhs_type.types.data[0]
            rhs_type = rhs_type.types.data[0]

        both_ints = isinstance(lhs_type, Integer) and isinstance(rhs_type, Integer)
        both_bools = lhs_type == Bool() and rhs_type == Bool()
        both_floats = isinstance(lhs_type, Float) and isinstance(rhs_type, Float)

        if both_ints: key = (lhs_type.signedness.data, op.op.data, rhs_type.signedness.data)
        if both_bools: key = (Signedness.UNSIGNED, op.op.data, Signedness.UNSIGNED)
        if both_floats: key = op.op.data

        operation = arithmetic_map[key](lhs.results[0], rhs.results[0])

        wrap = WrapOp.make(operation.results[0])
        rewriter.insert_op_before_matched_op(operation)
        rewriter.replace_matched_op(wrap)

class LowerLogical(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: hi.LogicalOp, rewriter: PatternRewriter):

        rhs_region = op.detach_region(op.rhs_region)

        lhs = llvm.LoadOp(op.lhs, IntegerType(1))        
        result = AllocateOp.make(IntegerType(1))
        store1 = llvm.StoreOp(lhs.results[0], result.results[0])
        rewriter.inline_block_after_matched_op(Block([lhs, store1]))
        surrounding_block = op.parent_block()
        after_block = surrounding_block.split_before(store1.next_op)

        if op.op.data == "and":
            cbr = cf.ConditionalBranch(lhs.results[0], rhs_region.block, [], after_block, [])
        if op.op.data == "or":
            cbr = cf.ConditionalBranch(lhs.results[0], after_block, [], rhs_region.block, [])
        surrounding_block.add_op(cbr)
        
        rhs_value = rhs_region.block.last_op.operands[0]
        load1 = llvm.LoadOp(rhs_value, IntegerType(1))
        store2 = llvm.StoreOp(load1.results[0], result.results[0])
        br = cf.Branch(after_block)
        rewriter.erase_op(rhs_region.block.last_op)
        rhs_region.block.add_ops([load1, store2, br])
        rhs_region.move_blocks_before(after_block)

        rewriter.replace_matched_op(result)

int_comparison_op_map = {
    Signedness.SIGNED:{"EQ":"eq", "NEQ":"ne", "LT":"slt", "GT":"sgt", "LE":"sle", "GE":"sge"},
    Signedness.UNSIGNED:{"EQ":"eq", "NEQ":"ne", "LT":"ult", "GT":"ugt", "LE":"ule", "GE":"uge"},
}

float_comparison_op_map = {"EQ":1, "GT":2, "GE":3, "LT":4, "LE":5, "NEQ":6}

class LowerComparison(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: hi.ComparisonOp, rewriter: PatternRewriter):
        lhs = UnwrapOp.create(operands=[op.lhs], result_types=[op.lhs_type.base_typ()])
        rhs = UnwrapOp.create(operands=[op.rhs], result_types=[op.rhs_type.base_typ()])

        lhs_type = op.lhs_type
        rhs_type = op.rhs_type

        if isinstance(op.lhs_type, Tuple) and isinstance(op.rhs_type, Tuple):
            lhs_type = lhs_type.types.data[0]
            rhs_type = rhs_type.types.data[0]

        if isinstance(lhs_type, Integer):
            opcode = int_comparison_op_map[lhs_type.signedness.data][op.op.data]
            cmp_op = arith.Cmpi(lhs.results[0], rhs.results[0], opcode)
        if isinstance(lhs_type, Float):
            opcode = float_comparison_op_map[op.op.data]
            cmp_op = arith.Cmpf(lhs.results[0], rhs.results[0], opcode)
        if isinstance(lhs_type, Bool):
            opcode = int_comparison_op_map[Signedness.UNSIGNED][op.op.data]
            cmp_op = arith.Cmpi(lhs.results[0], rhs.results[0], opcode)
        wrap = WrapOp.make(cmp_op.results[0])
        rewriter.inline_block_before_matched_op(Block([lhs, rhs, cmp_op]))
        rewriter.replace_matched_op(wrap)

class LowerEffectsApi(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: EffectsApiOp, rewriter: PatternRewriter):
        ptr = llvm.LLVMPointerType.opaque()
        void = llvm.LLVMVoidType()
        signatures = {
            "EffectRoot":([], void), "EffectCreate":([ptr, ptr], ptr), "EffectOwner":([ptr], ptr),
            "EffectRegion":([ptr], ptr),
            "EffectNew":([ptr, ptr, ptr], ptr), "EffectBind":([ptr, IntegerType(32), ptr], void),
            "EffectNewBound":([ptr, ptr, ptr, IntegerType(64)], ptr), "EffectArgs":([ptr], ptr),
            "EffectLocal":([ptr, ptr, ptr], ptr),
            "EffectLocalBound":([ptr, ptr, ptr, IntegerType(64)], ptr),
            "EffectStart":([ptr, ptr], void),
            "EffectStartLocal":([ptr, ptr], void),
            "coroutine_local":([ptr] * 4, void),
            "EnterRegionBoundary":([ptr, ptr], ptr), "LeaveRegionBoundary":([ptr], void),
            "EffectBinding":([IntegerType(32)], ptr), "EffectValue":([ptr], ptr), "EffectParent":([ptr], ptr),
            "SetEffectFrame":([ptr], ptr), "EffectEnter":([ptr] * 8, EffectLayout.installation),
            "EffectBegin":([ptr] * 3, EffectLayout.installation),
            "EffectPrepareGroup":([ptr] * 8, void),
            "EffectGroupTarget":([ptr, IntegerType(1)], ptr),
            "EffectFinishShared":([ptr], void),
            "EffectEnterRoot":([ptr] * 8, EffectLayout.installation),
            "EffectLeaveRoot":([ptr] * 3 + [EffectLayout.environment], void),
            "EffectTypeBound":([ptr, ptr, IntegerType(64)], void),
            "InitEffectSlot":([ptr, IntegerType(32), ptr], void),
            "EffectObjectMemory":([ptr, ptr, ptr], void),
            "EffectPublish":([ptr], void),
            "EffectBoundary":([ptr], ptr), "EffectInitial":([ptr], IntegerType(1)), "RegionChanged":([ptr], void),
            "RegionBucket":([ptr, ptr], ptr),
            "RegionBoundaryBucket":([ptr], ptr),
            "EffectCapture":([ptr, ptr, ptr, ptr, IntegerType(1)], EffectLayout.entry),
            "EffectReturned":([ptr, ptr, EffectLayout.environment, IntegerType(1)], void),
            "EffectContinue":([ptr, IntegerType(64), ptr, ptr, ptr], void), "EffectResume":([ptr], void),
            "EffectTailTarget":([ptr], void),
            "EffectTailEnter":([ptr, ptr], EffectLayout.tail), "EffectTailResume":([ptr, EffectLayout.tail], void),
            "EffectCancel":([ptr, ptr], void),
            "EffectInput":([], EffectLayout.input_type.base_typ()), "EffectSend":([ptr, EffectLayout.input_type.base_typ()], void),
            "EffectFinish":([ptr], void), "EffectLeave":([ptr, IntegerType(1), ptr, ptr, EffectLayout.environment], void),
            "EffectAbort":([ptr], void), "Cold":([], void),
            "ResourceEnter":([ptr, ptr, ptr], void), "ResourceLeave":([ptr], void), "ResourceAbort":([ptr], void),
            "EnableCompaction":([ptr], void), "CompactRegion":([ptr, ptr, IntegerType(32), IntegerType(32)], void),
            "ResourceRoot":([], EffectLayout.environment), "ResourceRootEnd":([ptr] * 3, void),
            "BorrowRoot":([], void), "EnterHandlerBoundary":([ptr], void),
            "BorrowBinding":([ptr], IntegerType(1)), "BorrowScope":([ptr], IntegerType(1)),
            "GuardRegionCell":([ptr, ptr, ptr, IntegerType(64)], void),
            "CreateBorrowedRegion":([ptr, ptr, IntegerType(64)], ptr),
            "InitBorrowSpec":([ptr, ptr, IntegerType(64)], void),
            "GuardRegionCellFromSpec":([ptr, ptr], void),
            "CreateRegionFromSpec":([ptr], ptr),
            "CreateTrackedRegion":([ptr, ptr], ptr), "TrackRegionCell":([ptr, ptr], ptr),
            "RemoveBorrowedRegion":([ptr, ptr], void), "TryRemoveRegion":([ptr], void),
        }
        linkage = llvm.LinkageAttr("external")
        declarations = [llvm.FuncOp(name, llvm.LLVMFunctionType(args, result), linkage) for name, (args, result) in signatures.items()]
        memory = llvm.FuncOp("EffectMemory", llvm.LLVMFunctionType([ptr], void), linkage)
        memory.properties["arg_attrs"] = ArrayAttr([DictionaryAttr({"llvm.nocapture":UnitAttr()})])
        memory.properties["passthrough"] = ArrayAttr([StringAttr("nofree")])
        memory.properties["no_unwind"] = UnitAttr()
        memory.properties["will_return"] = UnitAttr()
        rewriter.replace_matched_op([*declarations, memory])

class LowerEffectInvoke(RewritePattern):
    @staticmethod
    def inputs(body: Region):
        operands = (value for item in body.walk() for value in item.operands)
        inputs = tuple(dict.fromkeys(value for value in operands if not body.is_ancestor(value.owner)))
        mapping = {value:body.first_block.insert_arg(value.type, i) for i, value in enumerate(inputs)}
        for item in body.walk(): item.operands = [mapping.get(value, value) for value in item.operands]
        body.last_block.add_op(func.Return())
        return inputs

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: EffectInvokeOp, rewriter: PatternRewriter):
        body = op.detach_region(op.body)
        inputs = self.inputs(body)
        name = op.func_name.data
        typ = FunctionType.from_lists([value.type for value in inputs], [])
        # Use func.func so fixed stack temporaries are hoisted before LLVM inlines this body.
        function = func.FuncOp(name, typ, body)
        module = get_parent_module(op)
        attributes = ("cold", "noreturn") if op.cold else ("alwaysinline",)
        if op.retained: attributes = ("noinline",)
        function.attributes["passthrough"] = ArrayAttr([StringAttr(attr) for attr in attributes])
        rewriter.insert_op_before(function, module.body.block.first_op)
        rewriter.replace_matched_op(func.Call(name, inputs, []))

class LowerResource(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ResourceOp, rewriter: PatternRewriter):
        body = op.body
        operands = (value for item in body.walk() for value in item.operands)
        inputs = tuple(dict.fromkeys(value for value in operands if not body.is_ancestor(value.owner)))
        ptr = EffectLayout.pointer
        payload = llvm.LLVMStructType.from_type_list([value.type for value in inputs])
        schema = llvm.LLVMStructType.from_type_list([ptr, ptr, ptr, ptr, ptr, IntegerType(64), IntegerType(32), IntegerType(32), payload])
        record = AllocateOp.make(schema)
        argument = body.first_block.insert_arg(ptr, 0)
        stores, loads, mapping = [], [], {}
        for i, value in enumerate(inputs):
            source = llvm.GEPOp(argument, [0, 8, i], pointee_type=schema)
            load = llvm.LoadOp(source.results[0], value.type)
            target = llvm.GEPOp(record.results[0], [0, 8, i], pointee_type=schema)
            stores.extend([target, llvm.StoreOp(value, target.results[0])])
            loads.extend([source, load])
            mapping[value] = load.results[0]
        for item in body.walk(): item.operands = [mapping.get(value, value) for value in item.operands]
        body.first_block.insert_ops_before(loads, body.first_block.first_op)
        body.last_block.add_op(func.Return())
        function = func.FuncOp(op.func_name.data, ([ptr], []), op.detach_region(body))
        module = get_parent_module(op)
        rewriter.insert_op_before(function, module.body.block.first_op)
        address = AddrOfOp.from_stringattr(op.func_name)
        size = TypeSizeOp.create(attributes={"typ":schema}, result_types=[IntegerType(64)])
        outputs = llvm.ConstantOp(op.outputs, IntegerType(32))
        continuation = llvm.ConstantOp(op.continuation, IntegerType(32))
        for i, value in enumerate((size, outputs, continuation), 5):
            slot = llvm.GEPOp(record.results[0], [0, i], pointee_type=schema)
            stores.extend([value, slot, llvm.StoreOp(value.results[0], slot.results[0])])
        enter = llvm.CallOp("ResourceEnter", record.results[0], address.results[0], op.frame)
        capture = llvm.GEPOp(record.results[0], [0, 8, inputs.index(op.resource)], pointee_type=schema)
        rewriter.replace_matched_op([record, *stores, address, enter, capture], [record.results[0], capture.results[0]])

class LowerCoroStart(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroStartOp, rewriter: PatternRewriter):
        ptr = EffectLayout.pointer
        body = Block(arg_types=[ptr])
        schema = llvm.LLVMArrayType.from_size_and_type(op.count.value.data, ptr)
        frame = AllocateOp.make(schema)
        empty = llvm.ZeroOp.create(result_types=[schema])
        clear = llvm.StoreOp(empty.results[0], frame.results[0])
        target = "EffectStartLocal" if op.scoped else "EffectStart"
        start = llvm.CallOp(target, body.args[0], frame.results[0])
        body.add_ops([frame, empty, clear, start, llvm.ReturnOp.create()])
        typ = llvm.LLVMFunctionType([ptr], llvm.LLVMVoidType())
        function = llvm.FuncOp(op.func_name.data, typ, llvm.LinkageAttr("external"), body=Region(body), visibility=1)
        # A retaining call saves the entire frame that owns its handler table.
        mode = "alwaysinline" if op.scoped else "noinline"
        function.properties["passthrough"] = ArrayAttr([StringAttr(mode)])
        rewriter.replace_matched_op(function)


class LowerCoroEntry(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroEntryOp, rewriter: PatternRewriter):
        ptr = EffectLayout.pointer
        body = Block(arg_types=[ptr])
        storage = llvm.CallOp("EffectArgs", body.args[0], return_type=ptr)
        body.add_op(storage)
        values = []
        for i, typ in enumerate((ptr, *op.arg_types.data)):
            address = llvm.GEPOp(storage.results[0], [0, i], pointee_type=op.schema)
            value = llvm.LoadOp(address.results[0], typ, alignment=1)
            body.add_ops([address, value])
            values.append(value.results[0])
        previous = None
        if op.region_frame:
            saved_slot = llvm.GEPOp(storage.results[0], [0, 1 + len(op.arg_types)], pointee_type=op.schema)
            saved = llvm.LoadOp(saved_slot.results[0], ptr, alignment=1)
            cont = RegionContinuationOp.create(result_types=[ptr]) if op.uses else llvm.ZeroOp.create(result_types=[ptr])
            previous = RegionResumeOp.create(operands=[saved.results[0], cont.results[0]], result_types=[ptr])
            body.add_ops([saved_slot, saved, cont, previous])
        call = llvm.CallIndirectOp(values[0], *values[1:])
        body.add_op(call)
        if previous: body.add_op(RestoreOutputRegionFrameOp.make(previous.results[0]))
        body.add_op(llvm.ReturnOp.create())
        typ = llvm.LLVMFunctionType([ptr], llvm.LLVMVoidType())
        function = llvm.FuncOp(op.func_name.data, typ, llvm.LinkageAttr("external"), body=Region(body), visibility=1)
        function.properties["passthrough"] = ArrayAttr([StringAttr("alwaysinline")])
        rewriter.replace_matched_op(function)

class LowerCreateCoro(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CreateCoroOp, rewriter: PatternRewriter):
        vptr = AddrOfOp.from_stringattr(Coro().symbol())
        offset = llvm.ConstantOp(IntegerAttr.from_int_and_width(vtable_buffer_size(), 32), IntegerType(32))
        region_id = llvm.CallOp("RegionId", op.region, return_type=IntegerType(32))
        value = llvm.UndefOp(Coro().base_typ())
        ops = [vptr, offset, region_id, value]
        inputs = self.input_frame(op.inputs, op.region, ops)
        ops.append(inputs)
        for i, operand in enumerate((vptr.results[0], op.state, inputs.results[0], offset.results[0], region_id.results[0])):
            index = DenseArrayBase.from_list(IntegerType(64), [i])
            value = llvm.InsertValueOp(index, value.results[0], operand)
            ops.append(value)
        wrapped = WrapOp.make(value.results[0])
        rewriter.replace_matched_op([*ops, wrapped], [wrapped.results[0]])

    def input_frame(self, handles, region, ops):
        if not handles: return llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 64), IntegerType(64))
        schema = llvm.LLVMArrayType.from_size_and_type(len(handles), RegionStorage.pointer)
        storage = MallocOp.build(operands=[region], attributes={"typ":schema}, result_types=[RegionStorage.pointer])
        ops.append(storage)
        for i, handle in enumerate(handles):
            address = llvm.GEPOp(storage.results[0], [i], pointee_type=RegionStorage.pointer)
            ops.extend([address, llvm.StoreOp(handle, address.results[0])])
        return llvm.PtrToIntOp(storage.results[0])

class LowerCoroInputRegion(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroInputRegionOp, rewriter: PatternRewriter):
        value = UnwrapOp.create(operands=[op.value], result_types=[Coro().base_typ()])
        index = DenseArrayBase.from_list(IntegerType(64), [2])
        bits = llvm.ExtractValueOp(index, value.results[0], IntegerType(64))
        pointer = llvm.IntToPtrOp(bits.results[0])
        slot = llvm.GEPOp(pointer.results[0], [op.index.value.data], pointee_type=RegionStorage.pointer)
        handle = llvm.LoadOp(slot.results[0], RegionStorage.pointer)
        rewriter.replace_matched_op([value, bits, pointer, slot, handle], [handle.results[0]])

class LowerCopyHandler(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CopyHandlerOp, rewriter: PatternRewriter):
        ops = []
        for indices, typ in self.fields(op.typ):
            source = llvm.GEPOp(op.source, [0, *indices], pointee_type=op.typ)
            target = llvm.GEPOp(op.target, [0, *indices], pointee_type=op.typ)
            value = llvm.LoadOp(source.results[0], typ)
            store = llvm.StoreOp(value.results[0], target.results[0])
            # Only the installed snapshot is binding data; its source may be a mutable program value.
            store.attributes["tbaa"] = HANDLER_TBAA
            ops.extend([source, target, value, store])
        rewriter.replace_matched_op(ops)

    def fields(self, typ, indices=()):
        if not isinstance(typ, llvm.LLVMStructType):
            yield indices, typ
            return
        for index, field in enumerate(typ.types): yield from self.fields(field, (*indices, index))

class LowerEffectFence(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: EffectFenceOp, rewriter: PatternRewriter):
        ptr = llvm.LLVMPointerType.opaque()
        callee = "EffectPublish" if op.publish else "EffectMemory"
        if op.empty_type is not None and not op.publish:
            current = llvm.CallOp("invariant_load", op.value, return_type=ptr) if op.stable_type else llvm.LoadOp(op.value, ptr)
            typ = AddrOfOp.from_stringattr(op.empty_type)
            fence = llvm.CallOp("EffectObjectMemory", op.value, current.results[0], typ.results[0])
            rewriter.replace_matched_op([current, typ, fence])
            return
        if op.offset is not None:
            slot = llvm.GEPOp(op.value, [op.offset.value.data], pointee_type=ptr)
            data = llvm.LoadOp(slot.results[0], ptr)
            fence = llvm.CallOp(callee, data.results[0])
            results = [data.results[0]] if op.publish else []
            rewriter.replace_matched_op([slot, data, fence], results)
            return
        results = [op.value] if op.publish else []
        rewriter.replace_matched_op(llvm.CallOp(callee, op.value), results)

class LowerPrelude(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: PreludeOp, rewriter: PatternRewriter):
        print_decl = PrintfDeclOp.create()
        global_strs = {
            "i32_string":"%d\0A\00",
            "i64_string":"%lld\0A\00",
            "float_string":"%f\0A\00",
            "string_string":"%s\0A\00"
        }
        for key, value in global_strs.items():
            str_len = 6 if key == "i64_string" else 4
            str_type = llvm.LLVMArrayType.from_size_and_type(str_len, llvm.IntegerType(8))
            value = llvm.BytesAttr(value.encode())
            str_op = GlobalStrOp.create(attributes={"value":value, "sym_name":llvm.StringAttr(key), "str_type":str_type})
            rewriter.insert_op_before_matched_op(str_op)

        utils_api = UtilsAPIOp.create()

        ops = [utils_api]
        rewriter.inline_block_before_matched_op(Block(ops))
        rewriter.replace_matched_op(print_decl)

class LowerTypID(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TypIDOp, rewriter: PatternRewriter):
        alloca = AllocateOp.make(IntegerType(64))
        global_ptr = AddrOfOp.from_stringattr(op.typ_name)
        ptr_to_int = llvm.PtrToIntOp(global_ptr.results[0])
        store = llvm.StoreOp(ptr_to_int.results[0], alloca.results[0])
        rewriter.inline_block_before_matched_op(Block([global_ptr, ptr_to_int]))
        rewriter.insert_op_after_matched_op(store)
        rewriter.replace_matched_op(alloca)

class LowerGetFlag(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GetFlagOp, rewriter: PatternRewriter):
        gep_op = llvm.GEPOp(op.ptr, [0, 0], pointee_type=op.struct_typ)
        rewriter.replace_matched_op(gep_op)

class LowerSetFlag(RewritePattern):
    """
    Rewrites a SetFlagOp by creating a GetFlagOp and handling the new flag value.

    This pattern matches a SetFlagOp and replaces it with operations that get the flag
    and set its new value, either from an SSA value or by creating a TypIDOp for a given type name.
    """

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: SetFlagOp, rewriter: PatternRewriter):
        get_flag = GetFlagOp.create(operands=[op.ptr], attributes={"struct_typ":op.struct_typ}, result_types=[llvm.LLVMPointerType.opaque()])
        if isinstance(op.new_flag, SSAValue): typ_id_result: SSAValue = op.new_flag
        if isinstance(op.typ_name, StringAttr):
            type_name: StringAttr = op.typ_name
            typ_id = TypIDOp.create(result_types=[llvm.LLVMPointerType.opaque()],attributes={"typ_name":type_name})
            typ_id_result = typ_id.results[0]
        assign = AssignOp.create(operands=[get_flag.results[0], typ_id_result], attributes={"typ":IntegerType(64)})
        rewriter.insert_op_before_matched_op(get_flag)
        if(op.typ_name): rewriter.insert_op_before_matched_op(typ_id)
        rewriter.replace_matched_op(assign)

class LowerCheckFlag(RewritePattern):
    """A rewrite pattern that lowers CheckFlagOp operations into LLVM IR operations.

    This pattern handles type checking and comparison operations by:
    1. For builtin types: Performs direct pointer comparison
    2. For custom types: Implements subtype testing using a hash table-based approach
       with the following components:
       - Table size and hash coefficient lookups
       - Subtype test function calls
       - Hash table pointer dereferencing

    The pattern generates LLVM IR that performs the appropriate type checking
    based on the input operation's type name and structure type.
    """
    @staticmethod
    def nil_test(tag, nil, ops):
        zero = llvm.ZeroOp.create(result_types=[IntegerType(64)])
        empty = mid.ComparisonOp.make(tag, zero.results[0], "EQ")
        tagged = mid.ComparisonOp.make(tag, nil, "EQ")
        either = arith.OrI(tagged.results[0], empty.results[0])
        ops.extend([zero, empty, tagged, either])
        return either

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CheckFlagOp, rewriter: PatternRewriter):
        if op.parameterization:
            call = llvm.CallOp("type_value", op.ptr, op.parameterization, return_type=IntegerType(1))
            rewriter.insert_op_before_matched_op(call)
            rewriter.replace_matched_op(WrapOp.make(call.results[0]))
            return

        vptr = llvm.LoadOp(op.ptr, llvm.LLVMPointerType.opaque())
        vptr_int = llvm.PtrToIntOp(vptr.results[0], IntegerType(64))
        candidate_ptr = AddrOfOp.from_stringattr(op.typ_name)
        candidate = llvm.PtrToIntOp(candidate_ptr.results[0], IntegerType(64))
        header = [vptr, vptr_int, candidate_ptr, candidate]

        if op.typ_name.data in builtin_types and op.typ_name.data not in ["nil_typ", "any_typ"]:
            eq = mid.ComparisonOp.make(vptr_int.results[0], candidate.results[0], "EQ")
            rewriter.inline_block_before_matched_op(Block([*header, eq]))
            wrap = WrapOp.make(eq.results[0])
            rewriter.replace_matched_op(wrap)
            return

        if op.typ_name.data == "nil_typ":
            either = self.nil_test(vptr_int.results[0], candidate.results[0], header)
            rewriter.inline_block_before_matched_op(Block(header))
            if op.neg: 
                false = llvm.ZeroOp.create(result_types=[IntegerType(1)])
                either = mid.ComparisonOp.make(either.results[0], false.results[0], "EQ")
                rewriter.inline_block_before_matched_op(Block([false, either]))
            wrap = WrapOp.make(either.results[0])
            rewriter.replace_matched_op(wrap)
            return

        # i64 %tbl_size, i64 %hash_coef, i64 %cand_id, i64 %candidate, ptr %tbl
        ints_tbl_type = llvm.LLVMArrayType.from_size_and_type(3, IntegerType(64))
        ptrs_tbl_type = llvm.LLVMArrayType.from_size_and_type(3, llvm.LLVMPointerType.opaque())
        vtbl_type = llvm.LLVMStructType.from_type_list([ints_tbl_type, ptrs_tbl_type])
        prime_ptr = llvm.GEPOp(vptr.results[0], [0, 0, 1], pointee_type=vtbl_type)
        tbl_size_ptr = llvm.GEPOp(vptr.results[0], [0, 0, 2], pointee_type=vtbl_type)
        subtype_test_ptr = llvm.GEPOp(vptr.results[0], [0, 1, 0], pointee_type=vtbl_type)
        hash_tbl_ptr_ptr = llvm.GEPOp(vptr.results[0], [0, 1, 1], pointee_type=vtbl_type)

        prime = llvm.LoadOp(prime_ptr.results[0], IntegerType(64))
        tbl_size = llvm.LoadOp(tbl_size_ptr.results[0], IntegerType(64))
        subtype_test = llvm.LoadOp(subtype_test_ptr.results[0], llvm.LLVMPointerType.opaque())
        hash_tbl_ptr = llvm.LoadOp(hash_tbl_ptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        wrapper = AddrOfOp.from_string("subtype_test_wrapper")

        cand_id = llvm.LoadOp(candidate_ptr.results[0], IntegerType(64))

        ftype = FunctionType.from_lists(
            [llvm.LLVMPointerType.opaque(), IntegerType(64), IntegerType(64), IntegerType(64), IntegerType(64), llvm.LLVMPointerType.opaque()],
            [IntegerType(1)]
        )
        laundered = builtin.UnrealizedConversionCastOp.create(operands=[wrapper.results[0]], result_types=[ftype])
        args = [subtype_test.results[0], tbl_size.results[0], prime.results[0], cand_id.results[0], candidate.results[0] , hash_tbl_ptr.results[0]]
        call = func.CallIndirect(laundered.results[0], args, [IntegerType(1)])

        fields = [prime_ptr, tbl_size_ptr, subtype_test_ptr, hash_tbl_ptr_ptr]
        loads = [prime, tbl_size, subtype_test, wrapper, hash_tbl_ptr, cand_id]
        lookup = [*fields, *loads, laundered, call]
        if op.may_be_nil:
            nil = AddrOfOp.from_string("nil_typ")
            tag = llvm.PtrToIntOp(nil.results[0], IntegerType(64))
            header.extend([nil, tag])
            empty = self.nil_test(vptr_int.results[0], tag.results[0], header)
            false = llvm.ZeroOp.create(result_types=[IntegerType(1)])
            call = scf.If(empty, [IntegerType(1)], [false, scf.Yield(false)], [*lookup, scf.Yield(call)])
            lookup = [call]
        rewriter.inline_block_before_matched_op(Block([*header, *lookup]))
        rewriter.replace_matched_op(WrapOp.make(call.results[0]))

class LowerAllocate(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: AllocateOp, rewriter: PatternRewriter):
        alloca_size = llvm.ConstantOp(llvm.IntegerAttr.from_int_and_width(1, 32), llvm.IntegerType(32))
        alloca = llvm.AllocaOp(alloca_size.results[0], elem_type=op.typ, alignment=0)
        rewriter.insert_op_before_matched_op(alloca_size)
        rewriter.replace_matched_op(alloca)

class LowerBufferIndexation(RewritePattern):
    """
    Rewrites BufferIndexationOp to LLVM operations for buffer indexing.

    This pattern lowers high-level buffer indexing operations to lower-level
    LLVM pointer arithmetic and memory access operations.
    """

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: BufferIndexationOp, rewriter: PatternRewriter):
        type_size = TypeSizeOp.create(attributes={"typ":op.typ}, result_types=[IntegerType(64)])
        buf_ptr = llvm.LoadOp(op.receiver, llvm.LLVMPointerType.opaque())
        idx = llvm.LoadOp(op.index, IntegerType(32))
        idx_64 = arith.ExtSIOp(idx.results[0], IntegerType(64))
        idx_bytes = arith.Muli(idx_64.results[0], type_size.results[0])
        gep1 = llvm.GEPOp.from_mixed_indices(buf_ptr.results[0], [idx_bytes.results[0]], pointee_type=IntegerType(8))
        rewriter.inline_block_before_matched_op(Block([buf_ptr, idx, null, gep0, idx_bytes]))
        rewriter.replace_matched_op(gep1)

class LowerRegionOfBuffer(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: RegionOfBufferOp, rewriter: PatternRewriter):
        payload = llvm.LoadOp(op.buffer, llvm.LLVMPointerType.opaque())
        header = llvm.GEPOp(payload.results[0], [-8], pointee_type=IntegerType(8))
        region = llvm.CallOp("buffer_region", header.results[0], return_type=llvm.LLVMPointerType.opaque())
        region.attributes["tbaa"] = BUFFER_HEADER_TBAA
        rewriter.inline_block_before_matched_op(Block([payload, header]))
        rewriter.replace_matched_op(region)

class LowerRegionOfCoroutine(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: RegionOfCoroutineOp, rewriter: PatternRewriter):
        active_slot = llvm.GEPOp(op.coroutine, [0, 1], pointee_type=CoroLayout.handle)
        active = llvm.LoadOp(active_slot.results[0], llvm.LLVMPointerType.opaque())
        region = llvm.CallOp("EffectRegion", active.results[0], return_type=EffectLayout.pointer)
        rewriter.inline_block_before_matched_op(Block([active_slot, active]))
        rewriter.replace_matched_op(region)

class LowerCoroutineRegionSlot(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroutineRegionSlotOp, rewriter: PatternRewriter):
        state_slot = llvm.GEPOp(op.coroutine, [0, 0], pointee_type=CoroLayout.handle)
        state = llvm.LoadOp(state_slot.results[0], llvm.LLVMPointerType.opaque())
        output_slot = llvm.GEPOp(state.results[0], [0, 3, 0, op.index.value.data], pointee_type=op.state_type)
        rewriter.inline_block_before_matched_op(Block([state_slot, state]))
        rewriter.replace_matched_op(output_slot)

class LowerCreateTuple(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CreateTupleOp, rewriter: PatternRewriter):
        alloca = AllocateOp.make(op.typ)
        for i, value in enumerate(op.values):
            gep = llvm.GEPOp(alloca.results[0], [0, i], pointee_type=op.typ)
            store = llvm.StoreOp(value, gep.results[0])
            rewriter.insert_op_after_matched_op(store)
            rewriter.insert_op_after_matched_op(gep)
        rewriter.replace_matched_op(alloca)

class LowerTypeSize(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TypeSizeOp, rewriter: PatternRewriter):
        null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
        gep = llvm.GEPOp(null.results[0], [1], pointee_type=op.typ)
        ptrtoint = llvm.PtrToIntOp(gep.results[0], IntegerType(64))
        rewriter.inline_block_before_matched_op(Block([null, gep]))
        rewriter.replace_matched_op(ptrtoint)

class LowerTypeAlignment(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TypeAlignmentOp, rewriter: PatternRewriter):
        null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
        struct_type = llvm.LLVMStructType.from_type_list([IntegerType(8), op.typ])
        gep = llvm.GEPOp(null.results[0], [0, 1], pointee_type=struct_type)
        ptrtoint = llvm.PtrToIntOp(gep.results[0], IntegerType(64))
        rewriter.inline_block_before_matched_op(Block([null, gep]))
        rewriter.replace_matched_op(ptrtoint)

class LowerMalloc(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: MallocOp, rewriter: PatternRewriter):
        malloc_size = TypeSizeOp.create(attributes={"typ":op.typ}, result_types=[IntegerType(64)])
        malloc = allocation_call(op.region, malloc_size.results[0])
        rewriter.insert_op_before_matched_op(malloc_size)
        rewriter.replace_matched_op(malloc)

class LowerPlaceIntoBuffer(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: PlaceIntoBufferOp, rewriter: PatternRewriter):
        fat_base = FatPtr.basic('').base_typ()
        offset_ptr = llvm.GEPOp(op.fat_ptr, [0,3], pointee_type=fat_base)
        offset = llvm.LoadOp(offset_ptr.results[0], IntegerType(32))
        ones = llvm.ConstantOp(IntegerAttr.from_int_and_width(-1, 32), IntegerType(32))
        eq = mid.ComparisonOp.make(ones.results[0], offset.results[0], "EQ")
        data_ptr_ptr = llvm.GEPOp(op.fat_ptr, [0,1], pointee_type=fat_base)
        data_ptr_if_boxed = llvm.LoadOp(data_ptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        data_ptr = arith.Select(eq.results[0], data_ptr_ptr.results[0], data_ptr_if_boxed.results[0])
        vptr = llvm.LoadOp(op.fat_ptr, llvm.LLVMPointerType.opaque())
        data_size_ptr = llvm.GEPOp(vptr.results[0], [6], pointee_type=llvm.LLVMPointerType.opaque())
        data_size = llvm.LoadOp(data_size_ptr.results[0], IntegerType(64))
        false = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1))
        args = [op.buf, data_ptr.results[0], data_size.results[0], false.results[0]]
        # declare void @llvm.memcpy.inline.p0.p0.i64(ptr <dest>, ptr <src>, i64 <len>, i1 <isvolatile>)
        memcpy = llvm.CallIntrinsicOp("llvm.memcpy.inline.p0.p0.i64", [args], [llvm.LLVMVoidType()])
        ops = [offset_ptr, offset, ones, eq,data_ptr_ptr, data_ptr_if_boxed, data_ptr, data_size_ptr, data_size, false]
        rewriter.inline_block_before_matched_op(Block(ops))
        rewriter.replace_matched_op(memcpy)

class LowerFromBuffer(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: FromBufferOp, rewriter: PatternRewriter):
        fat_base = FatPtr.basic('').base_typ()
        alloca = AllocateOp.make(fat_base)
        data_size_ptr = llvm.GEPOp(op.vptr, [6], pointee_type=llvm.LLVMPointerType.opaque())
        data_size = llvm.LoadOp(data_size_ptr.results[0], IntegerType(64))
        threshold = llvm.ConstantOp(IntegerAttr.from_int_and_width(128, 64), IntegerType(64))
        small_struct = mid.ComparisonOp.make(data_size.results[0], threshold.results[0], "LE")
        malloc = allocation_call(None, data_size.results[0])
        false = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1))
        args = [op.buf, malloc.results[0], data_size.results[0], false.results[0]]
        memcpy0 = llvm.CallIntrinsicOp("llvm.memcpy.inline.p0.p0.i64", [args], [llvm.LLVMVoidType()])
        content_ptr = arith.Select(small_struct.results[0], op.buf, malloc.results[0])
        args = [content_ptr.results[0], alloca.results[0], data_size.results[0], false.results[0]]
        memcpy1 = llvm.CallIntrinsicOp("llvm.memcpy.inline.p0.p0.i64", [args], [llvm.LLVMVoidType()])
        ops = [data_ptr_ptr, data_size, threshold, small_struct, malloc, false, memcpy0, content_ptr, memcpy1]
        rewriter.inline_block_before_matched_op(Block(ops))
        rewriter.replace_matched_op(alloca)

class LowerParameterization(RewritePattern):
    @classmethod
    def has_parameter(cls, ids):
        return any(isinstance(item, IntegerAttr) or isinstance(item, ArrayAttr) and cls.has_parameter(item) for item in ids)

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ParameterizationOp, rewriter: PatternRewriter):
        module = get_parent_module(op)
        if not isinstance(module, ModuleOp):
            raise Exception([*module.block.ops])
        name = op.name_hierarchy.data[0]
        name = StringAttr("_parameterization_" + name.data)

        # if this parameterization already exists, erase op
        if SymbolTable.lookup_symbol(module, name):
            addr_of = AddrOfOp.from_stringattr(name)
            payload = llvm.GEPOp(addr_of.results[0], [1], pointee_type=llvm.LLVMPointerType.opaque())
            rewriter.replace_matched_op([addr_of, payload])
            return

        # if the parameterization is an unresolved type parameter, just return the corresponding op argument
        id = op.id_hierarchy.data[0]
        if isinstance(id, IntegerAttr):
            corresponding_type_arg = op.args[id.value.data]
            cast = builtin.UnrealizedConversionCastOp(operands=[corresponding_type_arg], result_types=[llvm.LLVMPointerType.opaque()])
            rewriter.replace_matched_op(cast)
            return

        needs_dynamic_allocation = self.has_parameter(op.id_hierarchy)
        typ = llvm.LLVMArrayType.from_size_and_type(len(op.name_hierarchy.data) + 2, llvm.LLVMPointerType.opaque())

        if needs_dynamic_allocation:
            rewriter.replace_matched_op(self.dynamic(op))
            return
        # all components of parameterization statically known, can be a static global
        glob = GlobalOp(
            sym_name=name,
            global_type=typ,
            linkage=llvm.LinkageAttr("weak_odr"),
            unnamed_addr=1,
            constant=True
        )
        ary = llvm.UndefOp(typ)
        glob_block = Block([ary])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        count = llvm.ConstantOp(IntegerAttr.from_int_and_width(op.region_counts.data[0].as_tuple()[0], 64), IntegerType(64))
        count_ptr = llvm.IntToPtrOp(count.results[0])
        ary = llvm.InsertValueOp(dense_ary, ary.results[0], count_ptr.results[0])
        glob_block.add_ops([count, count_ptr, ary])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
        id = op.id_hierarchy.data[0]
        addr_of = AddrOfOp.from_stringattr(id)
        ary = llvm.InsertValueOp(dense_ary, ary.results[0], addr_of.results[0])
        glob_block.add_ops([addr_of, ary])
        for i, id_i in enumerate(op.id_hierarchy.data):
            if i == 0: continue
            dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [i + 1])
            parameterization = ParameterizationOp.make([], id_i, op.name_hierarchy.data[i], op.region_counts.data[i])
            ary = llvm.InsertValueOp(dense_ary, ary.results[0], parameterization.results[0])
            glob_block.add_ops([parameterization, ary])
        null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [len(op.id_hierarchy.data) + 1])
        ary = llvm.InsertValueOp(dense_ary, ary.results[0], null.results[0])
        ret = llvm.ReturnOp.create(operands=[ary.results[0]])
        glob_block.add_ops([null, ary, ret])
        glob_region = Region([glob_block])
        glob.regions = (glob_region,)
        glob_region.parent = glob
        rewriter.insert_op_before(glob, module.body.block.first_op)
        final_addr = AddrOfOp.from_stringattr(name)
        payload = llvm.GEPOp(final_addr.results[0], [1], pointee_type=llvm.LLVMPointerType.opaque())
        rewriter.replace_matched_op([final_addr, payload])

    def dynamic(self, op):
        id = op.id_hierarchy.data[0]
        count_ops = self.count(op)
        addr_of = AddrOfOp.from_stringattr(id)
        ops = [*count_ops, addr_of]
        values = [count_ops[-1].results[0], addr_of.results[0]]
        for i, id_i in enumerate(op.id_hierarchy.data):
            if i == 0: continue
            counts = op.region_counts.data[i]
            parameterization = ParameterizationOp.make(op.args, id_i, op.name_hierarchy.data[i], counts)
            ops.append(parameterization)
            values.append(parameterization.results[0])
        cache = StringAttr(f"_type_cache_{len(values)}_{id.data}")
        ops.append(TypeCacheOp.create(operands=values, attributes={"cache":cache}, result_types=[llvm.LLVMPointerType.opaque()]))
        return ops


    @staticmethod
    def count(op):
        fixed, *coefficients = op.region_counts.data[0].as_tuple()
        ops = []
        for minimum in (0, 1):
            factors = coefficients[minimum * len(op.args):(minimum + 1) * len(op.args)]
            parameters = [arg for arg, count in zip(op.args, factors) for _ in range(count)]
            attrs = {"base":IntegerAttr(fixed if minimum == 0 else 0, IntegerType(64)), "minimum":IntegerAttr(minimum, IntegerType(64))}
            ops.append(RegionSizeOp.create(operands=parameters, attributes=attrs, result_types=[IntegerType(64)]))
        attrs = {"base":IntegerAttr(0, IntegerType(64))}
        value = RegionSumOp.create(operands=[item.results[0] for item in ops], attributes=attrs, result_types=[IntegerType(64)])
        return [*ops, value]

class LowerDataSize(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: DataSizeOp, rewriter: PatternRewriter):
        vptr = llvm.LoadOp(op.parameterization, llvm.LLVMPointerType.opaque())
        data_size_fn_ptr = llvm.GEPOp(vptr.results[0], [6], pointee_type=llvm.LLVMPointerType.opaque())
        size_alignment_tuple = llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])
        ftype = FunctionType.from_lists([llvm.LLVMPointerType.opaque()], [size_alignment_tuple])
        data_size_fn = llvm.LoadOp(data_size_fn_ptr.results[0], llvm.LLVMPointerType.opaque())

        call = llvm.CallOp("size_wrapper", data_size_fn.results[0], op.parameterization, return_type=size_alignment_tuple)
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])

        rewriter.inline_block_before_matched_op(Block([vptr, data_size_fn_ptr, data_size_fn]))
        rewriter.replace_matched_op(call)

class LowerSize(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: SizeOp, rewriter: PatternRewriter):
        vptr = llvm.LoadOp(op.parameterization, llvm.LLVMPointerType.opaque())
        size_fn_ptr = llvm.GEPOp(vptr.results[0], [9], pointee_type=llvm.LLVMPointerType.opaque())
        size_alignment_tuple = llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])
        ftype = FunctionType.from_lists([llvm.LLVMPointerType.opaque()], [size_alignment_tuple])
        size_fn = llvm.LoadOp(size_fn_ptr.results[0], llvm.LLVMPointerType.opaque())

        call = llvm.CallOp("size_wrapper", size_fn.results[0], op.parameterization, return_type=size_alignment_tuple)
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])

        rewriter.inline_block_before_matched_op(Block([vptr, size_fn_ptr, size_fn]))
        rewriter.replace_matched_op(call)

class LowerNew(RewritePattern):
    """
    A rewrite pattern that lowers the NewOp to LLVM dialect operations.
    This pattern performs the following steps:
    1. Allocates memory for the new object using MallocOp
    2. Sets up the object's virtual table pointer
    3. Initializes the object's fat pointer representation, which includes:
       - A pointer to the allocated memory
       - The virtual table pointer
       - Any additional type information required
    4. Handles any necessary parameterizations for generic types
    The resulting LLVM operations provide a low-level representation of object creation.
    """

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: NewOp, rewriter: PatternRewriter):

        vptr = AddrOfOp.from_stringattr(op.class_name)
        self_parameterization_type = llvm.LLVMArrayType.from_size_and_type(len(op.parameterizations) + 1, llvm.LLVMPointerType.opaque())
        self_parameterization = AllocateOp.make(self_parameterization_type)
        store5 = llvm.StoreOp(vptr.results[0], self_parameterization.results[0])
        rewriter.inline_block_before_matched_op(Block([vptr, self_parameterization, store5]))
        for i, parameterization in enumerate(op.parameterizations):
            gep = llvm.GEPOp(self_parameterization.results[0], [i + 1], pointee_type=llvm.LLVMPointerType.opaque())
            store = llvm.StoreOp(parameterization, gep.results[0])
            rewriter.inline_block_before_matched_op(Block([gep, store]))
        size_align = DataSizeOp.make(self_parameterization.results[0])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        malloc_size = llvm.ExtractValueOp(dense_ary, size_align.results[0], IntegerType(64))

        region_ops, region = region_value(op.region)
        malloc = allocation_call(region, malloc_size.results[0])
        region_id = llvm.CallOp("RegionId", region, return_type=IntegerType(32))
        region_id.properties["operandSegmentSizes"] = DenseArrayBase.from_list(IntegerType(32), [1, 0])
        region_id.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        
        offset = llvm.ConstantOp(IntegerAttr.from_int_and_width(vtable_buffer_size(), 32), IntegerType(32))
        unused = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 64), IntegerType(64))
        fat_base = FatPtr.basic("").base_typ()
        alloca = AllocateOp.make(fat_base)
        gep0 = llvm.GEPOp(alloca.results[0], [0,1], pointee_type=fat_base)
        gep1 = llvm.GEPOp(alloca.results[0], [0,2], pointee_type=fat_base)
        gep2 = llvm.GEPOp(alloca.results[0], [0,3], pointee_type=fat_base)
        gep3 = llvm.GEPOp(alloca.results[0], [0,4], pointee_type=fat_base)
        store0 = llvm.StoreOp(vptr.results[0], alloca.results[0])
        store1 = llvm.StoreOp(malloc.results[0], gep0.results[0])
        store2 = llvm.StoreOp(unused.results[0], gep1.results[0])
        store3 = llvm.StoreOp(offset.results[0], gep2.results[0])
        store4 = llvm.StoreOp(region_id.results[0], gep3.results[0])
        rewriter.inline_block_before_matched_op(Block([size_align, malloc_size, *region_ops, malloc, region_id, offset, unused]))

        if op.has_type_fields:
            for i, parameterization in enumerate(op.parameterizations):
                gep_i = llvm.GEPOp(malloc.results[0], [i], pointee_type=llvm.LLVMPointerType.opaque())
                store_i = llvm.StoreOp(parameterization, gep_i.results[0])
                rewriter.inline_block_before_matched_op(Block([gep_i, store_i]))

        hidden_start = len(op.parameterizations)
        for i, hidden_region in enumerate(op.hidden_regions):
            field_ops, field_gep = layout_field_address(malloc.results[0], op.typ.types.data, hidden_start + i)
            store_hidden = llvm.StoreOp(hidden_region, field_gep.results[0])
            invariant = InvariantOp.make(field_gep.results[0], 8)
            rewriter.inline_block_before_matched_op(Block([*field_ops, store_hidden, invariant]))
        rewriter.inline_block_after_matched_op(Block([gep0, gep1, gep2, gep3, store0, store1, store2, store3, store4]))
        rewriter.replace_matched_op(alloca)

class LowerLiteral(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: LiteralOp, rewriter: PatternRewriter):
        debug_code(op)
        large_string = isinstance(op.value, BytesAttr) and len(op.value.data) >= 4096
        if large_string and self.lower_string(op, rewriter): return
        if isinstance(op.value, StringAttr):
            alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            alphabet = alphabet + alphabet.lower() + "_"
            raw_string = "".join(char for char in op.value.data.replace(" ", "_") if char in alphabet)
            global_name = random_letters(5) + "_" + raw_string
            str_glob = GlobalOp(
                sym_name=StringAttr(global_name),
                global_type=op.typ,
                linkage=llvm.LinkageAttr("internal"),
                value=op.value,
                constant=True
            )
            top_level = get_parent_module(op)
            rewriter.insert_op_before(str_glob, top_level.body.block.first_op)
            addr_of = AddrOfOp.from_string(global_name)
            rewriter.replace_matched_op(addr_of)
            return
        constant = llvm.ConstantOp(op.value, op.typ)
        alloca = AllocateOp.make(op.typ)
        store = llvm.StoreOp(constant.results[0], alloca.results[0])
        rewriter.insert_op_before_matched_op(constant)
        rewriter.insert_op_after_matched_op(store)
        rewriter.replace_matched_op(alloca)
        debug_code(alloca)

    def lower_string(self, op: LiteralOp, rewriter: PatternRewriter) -> bool:
        uses = list(op.result.uses)
        if len(uses) != 1: return False
        target = uses[0].operation
        if not isinstance(target, BufferSetOp) or target.value is not op.result: return False
        if target.parameterization is not None or target.typ != op.typ: return False
        if not isinstance(op.typ, llvm.LLVMArrayType) or op.typ.type != IntegerType(8): return False
        if op.typ.size.data != len(op.value.data): return False
        name = random_letters(10) + "_string"
        constant = GlobalOp(global_type=op.typ, sym_name=name, linkage="internal", value=op.value, constant=True)
        module = get_parent_module(op)
        rewriter.insert_op_before(constant, module.body.block.first_op)
        source = AddrOfOp.from_string(name)
        size = llvm.ConstantOp(IntegerAttr.from_int_and_width(len(op.value.data), 64), IntegerType(64))
        ptr = llvm.LLVMPointerType.opaque()
        destination = BufferIndexationOp.create(operands=[target.receiver, target.index, size.results[0]], result_types=[ptr])
        copy = BufferCopyOp.create(operands=[source.result, destination.result, size.results[0]])
        # Only replace this literal's initialization copy; other array assignments keep their lowering.
        rewriter.insert_op_before([source, size, destination], target)
        rewriter.replace_op(target, copy)
        rewriter.erase_matched_op()
        return True

class LowerNext(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: NextOp, rewriter: PatternRewriter):
        one = llvm.ConstantOp(IntegerAttr.from_int_and_width(1, 32), IntegerType(32))
        load = llvm.LoadOp(op.operand, IntegerType(32))
        inc = mid.ArithmeticOp.make("ADD", load.results[0], one.results[0])
        store = llvm.StoreOp(inc.results[0], op.operand)
        rewriter.inline_block_after_matched_op(Block([one, inc, store]))
        rewriter.replace_matched_op(load)

class LowerPrintfDecl(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: PrintfDeclOp, rewriter: PatternRewriter):
        debug_code(op)
        i8_ptr = llvm.LLVMPointerType.opaque()
        printf_type = llvm.LLVMFunctionType([i8_ptr], output=llvm.IntegerType(32), is_variadic=True)
        printf_decl = llvm.FuncOp("printf", printf_type, linkage=llvm.LinkageAttr("external"))
        rewriter.replace_matched_op(printf_decl)
        debug_code(op)


class LowerCoroCreate(RewritePattern):
    @staticmethod
    def record(op, typ, before):
        if op.scoped:
            storage = AllocateOp.make(typ)
            zero = llvm.ZeroOp.create(result_types=[typ])
            clear = llvm.StoreOp(zero.results[0], storage.results[0])
            before.extend([storage, zero, clear])
            return storage
        size = TypeSizeOp.create(attributes={"typ":typ}, result_types=[IntegerType(64)])
        storage = allocation_call(op.region, size.results[0])
        before.extend([size, storage])
        return storage

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroCreateOp, rewriter: PatternRewriter):
        before = []
        state = self.record(op, op.state_type, before)
        active = self.record(op, CoroLayout.active, before)
        func_ptr = llvm.LoadOp(op.func, llvm.LLVMPointerType.opaque())
        trampoline = AddrOfOp.from_symbol(op.trampoline)
        output_count = CoroLayout(op.state_type).output_count
        continuation = op.continuation_slot.value.data if op.continuation_slot else None
        frame = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
        cells = [llvm.GEPOp(state.results[0], [0, 3, 0, i], pointee_type=op.state_type) for i in range(output_count)]
        null = frame.results[0]
        inits = [llvm.CallOp("InitRegionCell", cell.results[0], null) for i, cell in enumerate(cells) if i != continuation]
        if continuation is not None and not op.scoped:
            cell = cells[continuation].results[0]
            # This slot is fixed to the coroutine's own region; only returned-value cells are lazy.
            handle = llvm.StoreOp(op.region, cell)
            handle.attributes["tbaa"] = REGION_TBAA
            destination = llvm.GEPOp(cell, [1], pointee_type=llvm.LLVMPointerType.opaque())
            clear = llvm.StoreOp(null, destination.results[0])
            inits.extend([handle, destination, clear])
        frame_ops = [frame, *cells, *inits]
        if op.scoped:
            owner = AllocateOp.make(RegionStorage.cell)
            bind = llvm.CallOp("InitRegionCell", owner.results[0], op.region)
            frame_ops.extend([owner, bind, llvm.StoreOp(func_ptr.results[0], state.results[0])])
            init = llvm.CallOp("coroutine_local", state.results[0], active.results[0], owner.results[0], trampoline.results[0])
        else:
            init_args = [state.results[0], active.results[0], op.region, func_ptr.results[0], trampoline.results[0], op.inputs]
            init = llvm.CallOp("coroutine_init", *init_args)
        arg_slots = [llvm.GEPOp(state.results[0], [0, i + 4], pointee_type=op.state_type) for i, _arg in enumerate(op.args)]
        arg_stores = [llvm.StoreOp(arg, slot.results[0]) for arg, slot in zip(op.args, arg_slots)]
        handle = AllocateOp.make(CoroLayout.handle)
        state_slot = llvm.GEPOp(handle.results[0], [0, 0], pointee_type=CoroLayout.handle)
        active_slot = llvm.GEPOp(handle.results[0], [0, 1], pointee_type=CoroLayout.handle)
        stores = [llvm.StoreOp(state.results[0], state_slot.results[0]), llvm.StoreOp(active.results[0], active_slot.results[0])]
        setup = [init, *arg_slots, *arg_stores]
        before.extend([func_ptr, trampoline, *frame_ops, *setup])
        rewriter.inline_block_before_matched_op(Block(before))
        rewriter.inline_block_after_matched_op(Block([state_slot, active_slot, *stores]))
        rewriter.replace_matched_op(handle)

class LowerCoroTrampoline(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroTrampolineOp, rewriter: PatternRewriter):
        body = Block([])
        state = body.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        layout = CoroLayout(op.state_type)
        output_count = op.return_regions.value.data
        cells = [llvm.GEPOp(state, [0, 3, 0, i], pointee_type=op.state_type) for i in range(layout.output_count)]
        body.add_ops(cells)
        if op.local_cell:
            slot = llvm.GEPOp(state, [0, 0, 4], pointee_type=op.state_type)
            cells[output_count] = llvm.LoadOp(slot.results[0], EffectLayout.pointer)
            body.add_ops([slot, cells[output_count]])
        if op.region_inputs: self.captured_frame(body, cells, output_count)
        else: body.add_op(SetOutputRegionFrameOp.make([cell.results[0] for cell in cells]))
        if output_count > 1:
            slots = cells[:output_count]
            handle = MaterializeRegionOp.make(slots[0].results[0])
            stores = [llvm.StoreOp(handle.results[0], slot.results[0]) for slot in slots[1:]]
            body.add_ops([handle, *stores])
        arg_types = layout.arg_types
        arg_slots = [llvm.GEPOp(state, [0, i + 4], pointee_type=op.state_type) for i, _typ in enumerate(arg_types)]
        args = [llvm.LoadOp(slot.results[0], typ) for slot, typ in zip(arg_slots, arg_types)]
        func_slot = llvm.GEPOp(state, [0, 0, 0], pointee_type=op.state_type)
        func_ptr = llvm.LoadOp(func_slot.results[0], llvm.LLVMPointerType.opaque())
        func_ptr.attributes["tbaa"] = PROGRAM_TBAA
        empty = llvm.ZeroOp.create(result_types=[EffectLayout.pointer])
        consume = llvm.StoreOp(empty.results[0], func_slot.results[0])
        result_types = [] if op.ret_type == llvm.LLVMVoidType() else [op.ret_type]
        func_type = FunctionType.from_lists(arg_types, result_types)
        callee = builtin.UnrealizedConversionCastOp.create(operands=[func_ptr.results[0]], result_types=[func_type])
        call_args = [arg.results[0] for arg in args]
        call = func.CallIndirect(callee.results[0], call_args, result_types)
        setup = [*arg_slots, *args, func_slot, func_ptr, empty, consume, callee, call]
        body.add_ops(setup)
        if result_types and op.ret_flag:
            flag_slot = llvm.GEPOp(state, [0, 2, 0], pointee_type=op.state_type)
            result_slot = llvm.GEPOp(state, [0, 2, 1], pointee_type=op.state_type)
            flag = AddrOfOp.from_stringattr(op.ret_flag)
            body.add_ops([flag_slot, result_slot, flag, llvm.StoreOp(flag.results[0], flag_slot.results[0])])
            body.add_op(llvm.StoreOp(call.results[0], result_slot.results[0]))
        elif result_types:
            result_slot = llvm.GEPOp(state, [0, 2], pointee_type=op.state_type)
            body.add_ops([result_slot, llvm.StoreOp(call.results[0], result_slot.results[0])])
        body.add_op(func.Return())
        trampoline = func.FuncOp(op.func_name.data, ([llvm.LLVMPointerType.opaque()], []), region=Region([body]))
        rewriter.replace_matched_op(trampoline)

    @staticmethod
    def captured_frame(body, cells, output_count):
        ptr = llvm.LLVMPointerType.opaque()
        table = RegionTableOp.create(operands=[cell.results[0] for cell in cells], result_types=[ptr])
        null = llvm.ZeroOp.create(result_types=[ptr])
        inputs = RegionInputsOp.create(result_types=[ptr])
        body.add_ops([table, null, inputs])
        cont = cells[-1].results[0] if len(cells) > output_count else null.results[0]
        body.add_op(RegionInstallOp.create(operands=[table.results[0], inputs.results[0], cont], result_types=[ptr]))

class LowerCoroGetResult(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroGetResultOp, rewriter: PatternRewriter):
        state_slot = llvm.GEPOp(op.coro, [0, 0], pointee_type=CoroLayout.handle)
        state = llvm.LoadOp(state_slot.results[0], llvm.LLVMPointerType.opaque())
        result_slot = llvm.GEPOp(state.results[0], [0, 2], pointee_type=op.state_type)
        result = llvm.LoadOp(result_slot.results[0], op.result.type)
        rewriter.inline_block_before_matched_op(Block([state_slot, state, result_slot]))
        rewriter.replace_matched_op(result)

class LowerCoroCall(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroCallOp, rewriter: PatternRewriter):
        state_slot = llvm.GEPOp(op.coro, [0, 0], pointee_type=CoroLayout.handle)
        active_slot = llvm.GEPOp(op.coro, [0, 1], pointee_type=CoroLayout.handle)
        state = llvm.LoadOp(state_slot.results[0], llvm.LLVMPointerType.opaque())
        active = llvm.LoadOp(active_slot.results[0], llvm.LLVMPointerType.opaque())
        before = [state_slot, active_slot, state, active]
        if op.value:
            exchange = llvm.GEPOp(state.results[0], [0, 1], pointee_type=op.state_type)
            before.extend([exchange, llvm.StoreOp(op.value, exchange.results[0])])
        started_slot = llvm.GEPOp(state.results[0], [0, 0, 2], pointee_type=op.state_type)
        started_byte = llvm.LoadOp(started_slot.results[0], IntegerType(8))
        started = arith.TruncIOp(started_byte.results[0], IntegerType(1))
        before.extend([started_slot, started_byte, started])
        rewriter.inline_block_before_matched_op(Block(before))
        call_args = [state.results[0], active.results[0], started.results[0]]
        call = llvm.CallOp("coroutine_call", *call_args, return_type=IntegerType(1))
        call.properties["operandSegmentSizes"] = DenseArrayBase.from_list(IntegerType(32), [3, 0])
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        if not op.result:
            rewriter.replace_matched_op(call)
            return
        rewriter.insert_op_before_matched_op(call)
        exchange = llvm.GEPOp(state.results[0], [0, 1], pointee_type=op.state_type)
        rewriter.insert_op_before_matched_op(exchange)
        rewriter.replace_matched_op(llvm.LoadOp(exchange.results[0], op.result.type))

class LowerSetupException(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: SetupExceptionOp, rewriter: PatternRewriter):
        call = llvm.CallOp("setup_landing_pad")
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [0, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        rewriter.replace_matched_op(call)

class LowerSubtype(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: SubtypeOp, rewriter: PatternRewriter):
        call = llvm.CallOp(
            "subtype_test_wrapper", op.subtype_inner, op.tbl_size, op.hash_coef,
            op.cand_id, op.candidate, op.supertype_tbl, return_type=IntegerType(1)
        )
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [6, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        rewriter.replace_matched_op(call)

class LowerSetOffset(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: SetOffsetOp, rewriter: PatternRewriter):
        to_type = AddrOfOp.from_stringattr(op.to_typ)
        call = llvm.CallOp("set_offset", op.union, to_type.results[0])
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        rewriter.insert_op_before_matched_op(to_type)
        rewriter.replace_matched_op(call)

class LowerAnointTrampoline(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: AnointTrampolineOp, rewriter: PatternRewriter):
        call = llvm.CallOp("anoint_trampoline", op.tramp)
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [1, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        rewriter.replace_matched_op(call)

class LowerCoroYield(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroYieldOp, rewriter: PatternRewriter):
        before = []
        if op.value or op.result:
            state = llvm.CallOp("get_current_coroutine", return_type=llvm.LLVMPointerType.opaque())
            storage = llvm.LLVMStructType.from_type_list([CoroLayout.core, op.exchange_type])
            exchange = llvm.GEPOp(state.results[0], [0, 1], pointee_type=storage)
            before.extend([state, exchange])
        if op.value: before.append(llvm.StoreOp(op.value, exchange.results[0]))
        rewriter.inline_block_before_matched_op(Block(before))
        callee = "coroutine_yield_cold" if op.cold.value.data else "coroutine_yield"
        call = llvm.CallOp(callee)
        if not op.result:
            rewriter.replace_matched_op(call)
            return
        rewriter.insert_op_before_matched_op(call)
        result = llvm.LoadOp(exchange.results[0], op.result.type)
        rewriter.replace_matched_op(result)

class LowerUnwrap(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: UnwrapOp, rewriter: PatternRewriter):
        is_nil = op.operand.type == llvm.LLVMArrayType.from_size_and_type(0, IntegerType(8))
        if is_nil:
            noop = builtin.UnrealizedConversionCastOp(operands=[op.operand], result_types=[op.operand.type])
            rewriter.replace_matched_op(noop)
            return
        if op.operand.type != llvm.LLVMPointerType.opaque(): raise Exception(f"whoa buddy: operand is {op.operand.type}")
        if not isinstance(op.result.type, llvm.LLVMStructType):
            load = llvm.LoadOp(op.operand, op.result.type)
            rewriter.replace_matched_op(load)
            return
        result = llvm.UndefOp(op.result.type)
        for i, t in enumerate(op.result.type.types.data):
            rewriter.insert_op_before_matched_op(result)
            ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [i])
            gep = llvm.GEPOp(op.operand, [0, i], pointee_type=op.result.type)
            recurse = UnwrapOp.create(operands=[gep.results[0]], result_types=[t])
            result = llvm.InsertValueOp(ary, result.results[0], recurse.results[0])
            rewriter.inline_block_before_matched_op(Block([gep, recurse]))
        rewriter.replace_matched_op(result)

class LowerInvariant(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: InvariantOp, rewriter: PatternRewriter):
        ptr_size = llvm.ConstantOp(op.num_bytes, IntegerType(64))
        invariant = llvm.CallIntrinsicOp(
            "llvm.invariant.start.p0",
            [[ptr_size.results[0], op.ptr]], 
            [llvm.LLVMPointerType.opaque()]
        )
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        invariant.properties["operandSegmentSizes"] = operandSegmentSizes
        invariant.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        rewriter.insert_op_before_matched_op(ptr_size)
        rewriter.replace_matched_op(invariant)

class LowerWrap(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: WrapOp, rewriter: PatternRewriter):
        alloca = AllocateOp.make(op.operand.type)
        store = llvm.StoreOp(op.operand, alloca.results[0])
        fat_base = FatPtr.basic("").base_typ()
        rewriter.insert_op_after_matched_op(store)
        rewriter.replace_matched_op(alloca)

class LowerIntrinsic(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: IntrinsicOp, rewriter: PatternRewriter):
        call = llvm.CallIntrinsicOp(op.call_name.data, [op.args], [op.result.type])
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [op.num_args.value.data, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        rewriter.replace_matched_op(call)

class LowerMemCpy(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: MemCpyOp, rewriter: PatternRewriter):
        if llvm.LLVMArrayType.from_size_and_type(0, IntegerType(8)) in [op.type, op.source.type, op.dest.type]:
            rewriter.erase_matched_op()
            return
        if not isinstance(op.type, llvm.LLVMStructType):
            if op.type == Float64Type() and op.no_pad:
                int_load = llvm.LoadOp(op.source, IntegerType(64))
                rewriter.insert_op_before_matched_op(int_load)
                load = arith.SIToFPOp(int_load.results[0], Float64Type())
            else:
                load = llvm.LoadOp(op.source, op.type)
            store = llvm.StoreOp(load.results[0], op.dest)
            rewriter.insert_op_before_matched_op(load)
            rewriter.replace_matched_op(store)
            return
        for i, t in enumerate(op.type.types.data):
            gep0 = llvm.GEPOp(op.source, [0, i], pointee_type=op.type)
            gep1 = llvm.GEPOp(op.dest, [0, i], pointee_type=op.type)
            new_memcpy = MemCpyOp.make(gep0.results[0], gep1.results[0], t)
            rewriter.inline_block_before_matched_op(Block([gep0, gep1, new_memcpy]))
        rewriter.erase_matched_op()

def scalar_box_region(value, typ):
    if not isinstance(typ, (IntegerType, Float16Type, Float32Type, Float64Type)): return []
    slot = llvm.GEPOp(value, [0, 4], pointee_type=FatPtr.basic("").base_typ())
    zero = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 32), IntegerType(32))
    return [slot, zero, llvm.StoreOp(zero.results[0], slot.results[0])]


class LowerBox(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: BoxOp, rewriter: PatternRewriter):
        if op.from_typ_size.value.data <= 128:
            alloca = AllocateOp.make(op.to_typ)
            gep0 = llvm.GEPOp(alloca.results[0], [0, 1], pointee_type=op.to_typ)
            if len(op.from_typ_name.data) == 0: raise Exception("!!")
            vptr = AddrOfOp.from_stringattr(op.from_typ_name)
            store0 = llvm.StoreOp(vptr.results[0], alloca.results[0])
            memcpy = MemCpyOp.make(op.operand, gep0.results[0], op.from_typ)
            set_offset = SetOffsetOp.create(operands=[alloca.results[0]], attributes={"to_typ":op.to_typ_name})
            region = scalar_box_region(alloca.results[0], op.from_typ)
            rewriter.inline_block_after_matched_op(Block([gep0, memcpy, vptr, store0, *region, set_offset]))
            rewriter.replace_matched_op(alloca)
            return
        malloc = MallocOp.build(operands=[op.region], attributes={"typ":op.from_typ}, result_types=[llvm.LLVMPointerType.opaque()])
        alloca = AllocateOp.make(op.to_typ)
        gep0 = llvm.GEPOp(alloca.results[0],[0,1], pointee_type=op.to_typ)
        if len(op.from_typ_name.data) == 0:
            raise Exception(f"{op.from_typ}, {op.to_typ}, {op.from_typ_name}, {op.to_typ_name}")
        vptr = AddrOfOp.from_stringattr(op.from_typ_name)
        store0 = llvm.StoreOp(vptr.results[0], alloca.results[0])
        memcpy = MemCpyOp.make(op.operand, malloc.results[0], op.from_typ)
        invariant0 = InvariantOp.make(malloc.results[0], int(op.from_typ_size.value.data / 8))
        store1 = llvm.StoreOp(malloc.results[0], gep0.results[0])
        set_offset = SetOffsetOp.create(operands=[alloca.results[0]], attributes={"to_typ":op.to_typ_name})
        rewriter.inline_block_after_matched_op(Block([malloc, gep0, memcpy, vptr, store0, invariant0, store1, set_offset]))
        rewriter.replace_matched_op(alloca)

class LowerUnbox(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: UnboxOp, rewriter: PatternRewriter):
        if op.to_typ_size.value.data <= 128:
            alloca = AllocateOp.make(op.to_typ)
            gep = llvm.GEPOp(op.operand, [0,1], pointee_type=op.from_typ)
            memcpy = MemCpyOp.make(gep.results[0], alloca.results[0], op.to_typ)
            rewriter.inline_block_after_matched_op(Block([gep, memcpy]))
            rewriter.replace_matched_op(alloca)
            return
        data_ptr_ptr = llvm.GEPOp(op.operand, [0, 1], pointee_type=op.from_typ)
        data_ptr = llvm.LoadOp(data_ptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        alloca = AllocateOp.make(op.to_typ)
        memcpy = MemCpyOp.make(data_ptr.results[0], alloca.results[0], op.to_typ)
        rewriter.inline_block_after_matched_op(Block([data_ptr_ptr, data_ptr, memcpy]))
        rewriter.replace_matched_op(alloca)

class LowerToFatPtr(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ToFatPtrOp, rewriter: PatternRewriter):
        alloca = AllocateOp.make(op.to_typ)
        memcpy = MemCpyOp.make(op.operand, alloca.results[0], op.from_typ)
        set_offset = SetOffsetOp.create(operands=[alloca.results[0]], attributes={"to_typ":op.to_typ_name})
        ops = [memcpy, set_offset]
        rewriter.inline_block_after_matched_op(Block(ops))
        rewriter.replace_matched_op(alloca)

class LowerNarrow(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: NarrowOp, rewriter: PatternRewriter):
        alloca = AllocateOp.make(op.to_typ)
        operand = op.operand
        if op.region:
            block = op.region.detach_block(op.region.block)
            operand = block.first_op.results[0]
            rewriter.inline_block_before_matched_op(block)
        gep = llvm.GEPOp(operand, [0, 1], pointee_type=op.from_typ)
        memcpy = MemCpyOp.make(gep.results[0], alloca.results[0], op.to_typ)
        rewriter.inline_block_after_matched_op(Block([gep, memcpy]))
        rewriter.replace_matched_op(alloca)

class LowerUnionize(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: UnionizeOp, rewriter: PatternRewriter):
        operand = op.operand
        alloca = AllocateOp.make(op.to_typ)
        gep = llvm.GEPOp(alloca.results[0], [0, 1], pointee_type=op.to_typ)
        ops = [gep]
        if isinstance(op.from_typ, FatPtr) or isinstance(op.from_typ, TypeParameter):
            source = llvm.GEPOp(operand, [0, 1], pointee_type=op.from_typ)
            ops.append(source)
            memcpy = MemCpyOp.make(source.results[0], gep.results[0], IntegerType(hi.type_size(op.from_typ)))
        else:
            memcpy = MemCpyOp.make(operand, gep.results[0], op.from_typ)
        set_flag = SetFlagOp.create(operands=[alloca.results[0]], attributes={"struct_typ":op.to_typ, "typ_name":op.from_typ_name})
        result_ops = [*ops, memcpy, set_flag]
        if op.region:
            region_id = llvm.CallOp("RegionId", op.region, return_type=IntegerType(32))
            region_id.properties["operandSegmentSizes"] = DenseArrayBase.from_list(IntegerType(32), [1, 0])
            region_id.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
            region_ptr = llvm.GEPOp(alloca.results[0], [0, 4], pointee_type=FatPtr.basic("").base_typ())
            result_ops.extend([region_id, region_ptr, llvm.StoreOp(region_id.results[0], region_ptr.results[0])])
        rewriter.inline_block_after_matched_op(Block(result_ops))
        rewriter.replace_matched_op(alloca)

class LowerReUnionize(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ReUnionizeOp, rewriter: PatternRewriter):
        # The common prefix copy in LowerReUnionize in patterns.mlir requires
        # the payload to start at the same offset in both tagged values.
        source, target = op.from_typ, op.to_typ
        if tuple_storage(source).alignment == tuple_storage(target).alignment: return
        tag = llvm.LLVMPointerType.opaque()
        payload = IntegerType(min(type_size(source), type_size(target)) - type_size(tag))
        result = AllocateOp.make(target)
        copy_tag = MemCpyOp.make(op.operand, result.results[0], tag)
        src = llvm.GEPOp(op.operand, [0, 1], pointee_type=source)
        dst = llvm.GEPOp(result.results[0], [0, 1], pointee_type=target)
        bits = llvm.LoadOp(src, payload, alignment=1)
        copy = llvm.StoreOp(bits, dst, alignment=1)
        rewriter.replace_matched_op([result, copy_tag, src, dst, bits, copy], [result.results[0]])

class LowerGlobal(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GlobalOp, rewriter: PatternRewriter):
        glob = llvm.GlobalOp(
            global_type=op.global_type,
            sym_name=op.sym_name,
            linkage=op.linkage,
            addr_space=op.addr_space.value,
            constant=op.constant,
            dso_local=op.dso_local,
            thread_local_=op.thread_local_,
            value=op.value,
            alignment=op.alignment,
            unnamed_addr=op.unnamed_addr,
            section=op.section
        )
        glob.regions = (op.detach_region(op.body),)
        rewriter.replace_matched_op(glob)




class LowerExternalTypeDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ExternalTypeDefOp, rewriter: PatternRewriter):
        first_tbl_type = llvm.LLVMArrayType.from_size_and_type(3, IntegerType(64))
        second_tbl_type = llvm.LLVMArrayType.from_size_and_type(7, llvm.LLVMPointerType.opaque())
        third_tbl_type = llvm.LLVMArrayType.from_size_and_type(op.vtbl_size.value.data, llvm.LLVMPointerType.opaque())
        vtbl_type = llvm.LLVMStructType.from_type_list([first_tbl_type, second_tbl_type, third_tbl_type])
        class_glob = GlobalOp(
            sym_name=op.class_name,
            global_type=vtbl_type,
            linkage=llvm.LinkageAttr("external"),
            constant=True
        )
        rewriter.replace_matched_op(class_glob)




class LowerGlobalStr(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GlobalStrOp, rewriter: PatternRewriter):
        debug_code(op)
        global_string = GlobalOp(
            sym_name=op.sym_name,
            global_type=op.str_type,
            value=llvm.StringAttr(op.value.data),
            linkage=llvm.LinkageAttr("external"),
            constant=True
        )
        rewriter.replace_matched_op(global_string)
        debug_code(op)

class LowerGlobalFptr(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GlobalFptrOp, rewriter: PatternRewriter):
        debug_code(op)
        global_fptr = GlobalOp(
            sym_name=op.global_name,
            global_type=llvm.LLVMPointerType.opaque(),
            linkage=llvm.LinkageAttr("internal")
        )
        global_fptr.attributes["thread_local_"] = UnitAttr()
        rewriter.replace_matched_op(global_fptr)
        debug_code(op)

class LowerPrintF(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: PrintFOp, rewriter: PatternRewriter):
        printf_call = llvm.CallOp(
            "printf",
            op.fmt_ptr,
            op.msg,
            return_type=llvm.IntegerType(32),
            variadic_args=1
        )
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        printf_call.properties["operandSegmentSizes"] = operandSegmentSizes
        printf_call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        ftype = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque()], output=llvm.IntegerType(32), is_variadic=True)
        printf_call.properties["var_callee_type"] = ftype
        rewriter.replace_matched_op(printf_call)

format_strings = {
    IntegerType(32):"i32_string", IntegerType(64):"i64_string", Float64Type():"float_string",
    llvm.LLVMStructType.from_type_list([llvm.LLVMPointerType.opaque()]):"string_string"
}

class LowerPrint(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: PrintOp, rewriter: PatternRewriter):
        debug_code(op)
        op_typ = op.typ
        load_type = op_typ
        is_string = op_typ == llvm.LLVMStructType.from_type_list([llvm.LLVMPointerType.opaque()])
        if is_string:
            load_type = llvm.LLVMPointerType.opaque()
        load = llvm.LoadOp(op.value, load_type)
        input_val = load.results[0]
        rewriter.insert_op_before_matched_op(load)
        if op_typ == IntegerType(1) or op_typ == IntegerType(8):
            cast_op = arith.ExtSIOp(input_val, IntegerType(32))
            rewriter.insert_op_before_matched_op(cast_op)
            input_val = cast_op.results[0]
            op_typ = IntegerType(32)

        if is_string:
            call = llvm.CallOp("puts", input_val, return_type=IntegerType(32))
            call.properties["operandSegmentSizes"] = DenseArrayBase.from_list(IntegerType(32), [1, 0])
            call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
            effects = "other = none, argMem = read, inaccessibleMem = readwrite"
            call.properties["memory_effects"] = llvm.MemEffectsAttr(effects)
            call.attributes["tbaa"] = BUFFER_PAYLOAD_TBAA
            rewriter.replace_matched_op(call)
            return

        format_str = AddrOfOp.from_string(format_strings[op_typ])
        printf_call = PrintFOp.create(operands=[format_str.result, input_val], result_types=[IntegerType(32)])
        
        rewriter.insert_op_before_matched_op(format_str)
        rewriter.replace_matched_op(printf_call)
        debug_code(op)

class LowerMain(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: MainOp, rewriter: PatternRewriter):
        debug_code(op)
        ret_val = llvm.ConstantOp(llvm.IntegerAttr.from_int_and_width(0,32), llvm.IntegerType(32))
        ret_op = func.Return(ret_val.results[0])
        last_block = op.body.last_block
        first_block = op.body.first_block
        if not last_block or not first_block: raise Exception("no blocks!")
        boundary_exit = last_block.last_op
        last_block.add_ops([ret_val, ret_op])
        argc = first_block.insert_arg(IntegerType(32), 0)
        argv = first_block.insert_arg(llvm.LLVMPointerType.opaque(), 1)
        setup = SetupExceptionOp.create(operands=[argc, argv])
        rewriter.insert_op_before(setup, first_block.first_op)
        resources = llvm.CallOp("ResourceRoot", return_type=EffectLayout.environment)
        indices = [DenseArrayBase.from_list(IntegerType(64), [i]) for i in range(3)]
        parts = [llvm.ExtractValueOp(index, resources.results[0], EffectLayout.pointer) for index in indices]
        first_block.insert_ops_after([resources, *parts], setup)
        release = llvm.CallOp("ResourceRootEnd", *[part.results[0] for part in parts])
        # Restore the enclosing resource and resumption chains before leaving the boundary.
        leave = isinstance(boundary_exit, llvm.CallOp) and boundary_exit.callee == SymbolRefAttr("LeaveRegionBoundary")
        last_block.insert_op_before(release, boundary_exit if leave else ret_val)
        if op.borrowing: first_block.insert_op_after(llvm.CallOp("BorrowRoot"), setup)
        body = op.detach_region(op.body)
        main_decl = func.FuncOp(op.main_name.data, FunctionType.from_lists([IntegerType(32), llvm.LLVMPointerType.opaque()], [IntegerType(32)]), region=body)
        rewriter.replace_matched_op(main_decl)
        debug_code(op)

class LowerAssign(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: AssignOp, rewriter: PatternRewriter):
        debug_code(op)
        if not isinstance(op.typ, llvm.LLVMArrayType):
            memcpy = MemCpyOp.make(op.value, op.target, op.typ)
            rewriter.replace_matched_op(memcpy)
            return
        if op.typ.size.data == 0:
            rewriter.erase_matched_op()
            return
        load = llvm.LoadOp(op.value, IntegerType(8 * op.typ.size.data))
        store = llvm.StoreOp(load.results[0], op.target)
        rewriter.insert_op_before_matched_op(load)
        rewriter.replace_matched_op(store)
        debug_code(op)

class LowerAddrOf(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: AddrOfOp, rewriter: PatternRewriter):
        #if len(op.global_name.root_reference.data) == 0: raise Exception("!")
        addr_of = AddressOfOp(global_name=op.global_name, result_type=llvm.LLVMPointerType.opaque())
        rewriter.replace_matched_op(addr_of)

class LowerAddressOf(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: AddressOfOp, rewriter: PatternRewriter):
        addr_of = llvm.AddressOfOp(global_name=op.global_name, result_type=llvm.LLVMPointerType.opaque())
        rewriter.replace_matched_op(addr_of)

class LowerWhile(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: WhileOp, rewriter: PatternRewriter):
        debug_code(op)
        surrounding_block = op.parent_block()
        condition_first_block = op.before_region.first_block
        condition_last_block = op.before_region.last_block
        body_last_block = op.loop_region.last_block
        body_first_block = op.loop_region.first_block
        if not surrounding_block or not condition_first_block or not condition_last_block or not body_last_block or not body_first_block:
            raise Exception("no blocks!")
        end_block = surrounding_block.split_before(op)
        # Short-circuit lowering can split the condition block. Bind the destinations now.
        for transfer in op.loop_region.walk():
            if not isinstance(transfer, (BreakOp, ContinueOp)) or transfer.to.parent is not op.before_region: continue
            transfer.successors[0] = end_block if isinstance(transfer, BreakOp) else condition_first_block
        op.before_region.move_blocks_before(end_block)
        br = cf.Branch(condition_first_block)
        surrounding_block.add_op(br)
        op.loop_region.move_blocks_before(end_block)
        br = cf.Branch(condition_first_block)
        body_last_block.add_op(br)
        last_op = condition_last_block.last_op
        if not last_op: raise Exception("no last op!")
        cbr = cf.ConditionalBranch(last_op.results[0], body_first_block, [], end_block, [])
        condition_last_block.add_op(cbr)
        rewriter.erase_matched_op()
        debug_code(op)

class LowerIf(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: IfOp, rewriter: PatternRewriter):
        debug_code(op)
        surrounding_block = op.parent_block()
        then_last_block = op.then_region.last_block
        then_first_block = op.then_region.first_block
        if not surrounding_block or not then_last_block or not then_first_block: raise Exception("no blocks!")
        end_block = surrounding_block.split_before(op)
        op.then_region.move_blocks_before(end_block)
        br = cf.Branch(end_block)
        then_last_block.add_op(br)
        if not isinstance(op.else_region, Region):
            cbr = cf.ConditionalBranch(op.condition, then_first_block, [], end_block, [])
            surrounding_block.add_op(cbr)
            rewriter.erase_matched_op()
            return
        else_last_block = op.else_region.last_block
        else_first_block = op.else_region.first_block
        if not else_last_block or not else_first_block: raise Exception("no blocks!")
        op.else_region.move_blocks_before(end_block)
        else_br = cf.Branch(end_block)
        else_last_block.add_op(else_br)
        cbr = cf.ConditionalBranch(op.condition, then_first_block, [], else_first_block, [])
        surrounding_block.add_op(cbr)
        rewriter.erase_matched_op()
        debug_code(op)

class LowerLoopTransfer(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: BreakOp | ContinueOp, rewriter: PatternRewriter):
        parent_block = op.parent_block()
        if not parent_block: raise ValueError("Loop transfer has no parent block")
        if op != parent_block.last_op:
            dead_block = parent_block.split_before(op.next_op)
            rewriter.replace_op(dead_block.last_op, cf.Branch(dead_block))
        rewriter.replace_matched_op(cf.Branch(op.to))


class LowerFPtrCall(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: FPtrCallOp, rewriter: PatternRewriter):
        debug_code(op)
        result_types = [] if op.ret_type == llvm.LLVMVoidType() else [op.ret_type]
        
        ftype = FunctionType.from_lists([arg.type for arg in op.args], result_types)
        laundered = builtin.UnrealizedConversionCastOp(operands=[op.fptr], result_types=[ftype])
        call_indirect = func.CallIndirect(laundered.results[0], [*op.args], result_types)
        rewriter.insert_op_before_matched_op(laundered)
        if op.ret_type == llvm.LLVMVoidType():
            rewriter.replace_matched_op(call_indirect)
            return
        rewriter.insert_op_before_matched_op(call_indirect)
        wrap = WrapOp.make(call_indirect.results[0])
        rewriter.replace_matched_op(wrap)
        debug_code(op)

class LowerRefer(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ReferOp, rewriter: PatternRewriter):
        alloca = AllocateOp.make(op.typ)
        memcpy = MemCpyOp.make(op.value, alloca.results[0], op.typ)
        rewriter.insert_op_after_matched_op(memcpy)
        rewriter.replace_matched_op(alloca)

class LowerParameterizationsArray(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ParameterizationsArrayOp, rewriter: PatternRewriter):
        ary_type = llvm.LLVMArrayType.from_size_and_type(len([*op.parameterizations]), llvm.LLVMPointerType.opaque())
        ary = AllocateOp.make(ary_type)
        for i, parameterization in enumerate(op.parameterizations):
            gep = llvm.GEPOp(ary.results[0], [0, i], pointee_type=ary_type)
            store = llvm.StoreOp(parameterization, gep.results[0])
            rewriter.inline_block_after_matched_op(Block([gep, store]))
        invariant = InvariantOp.make(ary.results[0], 8 * len([*op.parameterizations]))
        rewriter.insert_op_after_matched_op(invariant)
        rewriter.replace_matched_op(ary)

class LowerParameterizationIndexation(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ParameterizationIndexationOp, rewriter: PatternRewriter):
        current_param = op.parameterization
        indices = op.indices.data

        for i, index_attr in enumerate(indices):
            index = index_attr.value.data + 1
            ary_type = llvm.LLVMArrayType.from_size_and_type(len(indices) - i, llvm.LLVMPointerType.opaque())
            gep = llvm.GEPOp.from_mixed_indices(current_param, [0, index], pointee_type=ary_type)
            load = llvm.LoadOp(gep.results[0], llvm.LLVMPointerType.opaque())
            current_param = load.results[0]
            rewriter.inline_block_before_matched_op(Block([gep, load]))

        cast = builtin.UnrealizedConversionCastOp.create(operands=[current_param], result_types=[llvm.LLVMPointerType.opaque()])
        rewriter.replace_matched_op(cast)

class LowerMethodCall(RewritePattern):
    def dispatch_value(self, argument, tag, dynamic, ops):
        ptr = llvm.LLVMPointerType.opaque()
        if not dynamic:
            empty = llvm.ZeroOp.create(result_types=[ptr])
            ops.append(empty)
            return empty.results[0]
        payload_type = argument.type.types.data[1]
        index = DenseArrayBase.from_list(IntegerType(64), [1])
        data = llvm.ExtractValueOp(index, argument, payload_type)
        ops.append(data)
        if payload_type != ptr:
            data = llvm.IntToPtrOp(data.results[0])
            ops.append(data)
        # Type matching reads only the tag and object address, not the rest of a fat pointer or union.
        value = AllocateOp.make(llvm.LLVMArrayType.from_size_and_type(2, ptr))
        slot = llvm.GEPOp(value.results[0], [1], pointee_type=ptr)
        ops.extend([value, slot, llvm.StoreOp(tag, value.results[0]), llvm.StoreOp(data.results[0], slot.results[0])])
        return value.results[0]

    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: MethodCallLike, rewriter: PatternRewriter):

        result_type = None if op.ret_type_unq == llvm.LLVMVoidType() else op.ret_type_unq
        
        vptr = op.vptr()
        invariant1 = InvariantOp.make(vptr.results[0], op.vtable_size.value.data * 8)
        adjustment = op.adjustment(vtable_buffer_size())
        prefix = [vptr, invariant1]
        if isinstance(op, TypeMethodCallOp):
            bound = AddrOfOp.from_stringattr(op.class_name)
            adjustment = llvm.CallOp("get_offset", vptr.results[0], bound.results[0], return_type=IntegerType(32))
            prefix.append(bound)
        offsetted = llvm.GEPOp.from_mixed_indices(vptr.results[0], [adjustment.results[0]], pointee_type=llvm.LLVMPointerType.opaque())

        fptr_ptr = llvm.GEPOp.from_mixed_indices(offsetted.results[0], [op.offset.value.data], pointee_type=llvm.LLVMPointerType.opaque())
        fptr = llvm.LoadOp(fptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        arity = len(op.vptrs.data)
        ops = [*prefix, adjustment, offsetted, fptr_ptr, fptr]
        target = fptr.results[0]
        if arity or not isinstance(op, MethodCallOp):
            target = self.select_method(op, arity, target, ops)
        if op.handler_call: ops.append(llvm.CallOp("EffectTailTarget", target))
        call = llvm.CallIndirectOp(target, *op.method_args(), return_type=result_type)
        if op.cold: ops.append(llvm.CallOp("Cold"))
        if op.ret_type == llvm.LLVMVoidType():
            rewriter.inline_block_before_matched_op(Block(ops))
            rewriter.replace_matched_op(call)
            return
        rewriter.inline_block_before_matched_op(Block([*ops, call]))
        rewriter.replace_matched_op(WrapOp.make(call.results[0]))

    def select_method(self, op, arity, selector, ops):
        concrete_ary = llvm.LLVMStructType.from_type_list([llvm.LLVMPointerType.opaque()] * (2 * arity + 1))
        concrete_types = AllocateOp.make(concrete_ary)
        ops.append(concrete_types)

        ary_0 = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        for (i, element) in enumerate(op.vptrs.data):
            is_fat_ptr = op.args[i].type == FatPtr.basic("").base_typ() and isinstance(element, (NoneAttr, UnitAttr))
            is_type_param = op.args[i].type == TypeParameter.make("", "").base_typ()
            is_struct = isinstance(op.args[i].type, llvm.LLVMStructType)
            is_union = is_struct and len(op.args[i].type.types.data) == 2 and op.args[i].type.types.data[0] == llvm.LLVMPointerType.opaque()
            if is_fat_ptr or is_union or is_type_param:
                v = llvm.ExtractValueOp(ary_0, op.args[i], llvm.LLVMPointerType.opaque())
            else:
                v = AddrOfOp.from_stringattr(element)
            gep1 = llvm.GEPOp(concrete_types.results[0], [0, i], pointee_type=concrete_ary)
            store = llvm.StoreOp(v.results[0], gep1.results[0])
            ops.extend([v, gep1, store])
            value = self.dispatch_value(op.args[i], v.results[0], is_fat_ptr or is_union or is_type_param, ops)
            value_slot = llvm.GEPOp(concrete_types.results[0], [0, arity + i], pointee_type=concrete_ary)
            value_address = llvm.StoreOp(value, value_slot.results[0])
            ops.extend([value_slot, value_address])

        context_slot = llvm.GEPOp(concrete_types.results[0], [0, 2 * arity], pointee_type=concrete_ary)
        context_store = llvm.StoreOp(op.parameterizations, context_slot.results[0])
        ops.extend([context_slot, context_store])

        arguments = op.behavior_args(concrete_types.results[0])
        behavior_call = llvm.CallOp(op.wrapper_name(), selector, *arguments, return_type=llvm.LLVMPointerType.opaque())
        ops.append(behavior_call)
        return behavior_call.results[0]





class LowerBoxDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: BoxDefOp, rewriter: PatternRewriter):
        entry = Block([])
        to_typ = TypeParameter.make("", "").base_typ()

        ftype = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque()], to_typ)
        data_ptr = entry.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        parameterization = entry.insert_arg(llvm.LLVMPointerType.opaque(), 1)

        alloca = AllocateOp.make(to_typ)
        gep = llvm.GEPOp(alloca.results[0], [0, 1], pointee_type=to_typ)
        vptr = AddrOfOp.from_string(op.meth_name.data.replace("_box_",""))
        store = llvm.StoreOp(vptr.results[0], alloca.results[0])

        data_size_fn = AddrOfOp.from_string(op.meth_name.data.replace("_box_","_data_size_"))

        size_alignment_tuple = llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])

        call = llvm.CallOp("size_wrapper", data_size_fn.results[0], parameterization, return_type=size_alignment_tuple)
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        data_size = llvm.ExtractValueOp(dense_ary, call.results[0], IntegerType(64))
        false = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1))

        box_block = Block([])
        no_box_block = Block([])
        exit = Block([])

        threshold = llvm.ConstantOp(IntegerAttr.from_int_and_width(16, 64), IntegerType(64))
        small_struct = mid.ComparisonOp.make(data_size.results[0], threshold.results[0], "LE")
        br = cf.ConditionalBranch(small_struct.results[0], no_box_block, [], box_block, [])

        region = scalar_box_region(alloca.results[0], op.typ)
        entry.add_ops([alloca, gep, vptr, store, *region, data_size_fn, call, data_size, false, threshold, small_struct, br])

        malloc = allocation_call(None, data_size.results[0])
        
        args = [malloc.results[0], data_ptr, data_size.results[0], false.results[0]]
        memcpy0 = llvm.CallIntrinsicOp("llvm.memcpy.inline.p0.p0.i64", [args], [llvm.LLVMVoidType()])
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [4, 0])
        memcpy0.properties["operandSegmentSizes"] = operandSegmentSizes
        memcpy0.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        store_malloc = llvm.StoreOp(malloc.results[0], gep.results[0])
        br = cf.Branch(exit)
        box_block.add_ops([malloc, memcpy0, store_malloc, br])

        args = [gep.results[0], data_ptr, data_size.results[0], false.results[0]]
        memcpy1 = llvm.CallIntrinsicOp("llvm.memcpy.inline.p0.p0.i64", [args], [llvm.LLVMVoidType()])
        memcpy1.properties["operandSegmentSizes"] = operandSegmentSizes
        memcpy1.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        br = cf.Branch(exit)
        no_box_block.add_ops([memcpy1, br])

        unwrap = UnwrapOp.create(operands=[alloca.results[0]], result_types=[to_typ])
        ret = llvm.ReturnOp.create(operands=[unwrap.results[0]])
        exit.add_ops([unwrap, ret])

        body = Region([entry, box_block, no_box_block, exit])
        func_op = llvm.FuncOp(op.meth_name.data, ftype, body=body, linkage=llvm.LinkageAttr("external"))
        rewriter.replace_matched_op(func_op)

class LowerBoxUnionDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: BoxUnionDefOp, rewriter: PatternRewriter):
        entry = Block([])
        to_typ = TypeParameter.make("", "").base_typ()

        ftype = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque()], to_typ)
        data_ptr = entry.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        parameterization = entry.insert_arg(llvm.LLVMPointerType.opaque(), 1)

        alloca = AllocateOp.make(to_typ)
        gep = llvm.GEPOp(alloca.results[0], [0, 1], pointee_type=to_typ)
        vptr = AddrOfOp.from_string("union_typ")
        store = llvm.StoreOp(vptr.results[0], alloca.results[0])

        data_size_fn = AddrOfOp.from_string("_data_size_union_typ")

        size_alignment_tuple = llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])

        call = llvm.CallOp("size_wrapper", data_size_fn.results[0], parameterization, return_type=size_alignment_tuple)
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        data_size = llvm.ExtractValueOp(dense_ary, call.results[0], IntegerType(64))
        false = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1))

        right_size_block = Block([])
        box_decision_block = Block([])
        box_block = Block([])
        no_box_block = Block([])
        exit = Block([])
        
        thirtytwo = llvm.ConstantOp(IntegerAttr.from_int_and_width(32, 64), IntegerType(64))
        
        right_size = mid.ComparisonOp.make(data_size.results[0], thirtytwo.results[0], "EQ")
        br = cf.ConditionalBranch(right_size.results[0], right_size_block, [], box_decision_block, [])
        entry.add_ops([alloca, gep, vptr, store, data_size_fn, call, data_size, false, thirtytwo, right_size, br])

        threshold = llvm.ConstantOp(IntegerAttr.from_int_and_width(16, 64), IntegerType(64))
        small_struct = mid.ComparisonOp.make(data_size.results[0], threshold.results[0], "LE")
        br = cf.ConditionalBranch(small_struct.results[0], no_box_block, [], box_block, [])
        box_decision_block.add_ops([threshold, small_struct, br])

        memcpy = MemCpyOp.make(data_ptr, alloca.results[0], to_typ)
        br = cf.Branch(exit)
        right_size_block.add_ops([memcpy, br])
        
        malloc = allocation_call(None, data_size.results[0])
        
        args = [malloc.results[0], data_ptr, data_size.results[0], false.results[0]]
        memcpy = llvm.CallIntrinsicOp("llvm.memcpy.inline.p0.p0.i64", [args], [llvm.LLVMVoidType()])
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [4, 0])
        memcpy.properties["operandSegmentSizes"] = operandSegmentSizes
        memcpy.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        store_malloc = llvm.StoreOp(malloc.results[0], gep.results[0])
        br = cf.Branch(exit)
        box_block.add_ops([malloc, memcpy, store_malloc, br])

        args = [gep.results[0], data_ptr, data_size.results[0], false.results[0]]
        memcpy = llvm.CallIntrinsicOp("llvm.memcpy.inline.p0.p0.i64", [args], [llvm.LLVMVoidType()])
        memcpy.properties["operandSegmentSizes"] = operandSegmentSizes
        memcpy.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        br = cf.Branch(exit)
        no_box_block.add_ops([memcpy, br])

        unwrap = UnwrapOp.create(operands=[alloca.results[0]], result_types=[to_typ])
        ret = llvm.ReturnOp.create(operands=[unwrap.results[0]])
        exit.add_ops([unwrap, ret])

        body = Region([entry, right_size_block, box_decision_block, box_block, no_box_block, exit])
        func_op = llvm.FuncOp(op.meth_name.data, ftype, body=body, linkage=llvm.LinkageAttr("external"))
        rewriter.replace_matched_op(func_op)

class LowerUnboxDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: UnboxDefOp, rewriter: PatternRewriter):
        body_block = Block([])
        box_type = TypeParameter.make("", "").base_typ()
        body = Region([body_block])

        ftype = llvm.LLVMFunctionType([box_type, llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque()], llvm.LLVMVoidType())
        input = body_block.insert_arg(box_type, 0)
        parameterization = body_block.insert_arg(llvm.LLVMPointerType.opaque(), 1)
        destination = body_block.insert_arg(llvm.LLVMPointerType.opaque(), 2)

        wrapped = WrapOp.make(input)
        data_ptr_ptr = llvm.GEPOp(wrapped.results[0], [0, 1], pointee_type=box_type)
        data_ptr = llvm.LoadOp(data_ptr_ptr.results[0], llvm.LLVMPointerType.opaque())

        data_size_fn = AddrOfOp.from_string(op.meth_name.data.replace("_unbox_","_data_size_"))

        size_alignment_tuple = llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])

        call = llvm.CallOp("size_wrapper", data_size_fn.results[0], parameterization, return_type=size_alignment_tuple)
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        data_size = llvm.ExtractValueOp(dense_ary, call.results[0], IntegerType(64))

        threshold = llvm.ConstantOp(IntegerAttr.from_int_and_width(16, 64), IntegerType(64))
        small_struct = mid.ComparisonOp.make(data_size.results[0], threshold.results[0], "LE")

        source = arith.Select(small_struct.results[0], data_ptr_ptr.results[0], data_ptr.results[0])
        false = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1))
        args = [destination, source.results[0], data_size.results[0], false.results[0]]
        memcpy0 = llvm.CallIntrinsicOp("llvm.memcpy.inline.p0.p0.i64", [args], [llvm.LLVMVoidType()])
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [4, 0])
        memcpy0.properties["operandSegmentSizes"] = operandSegmentSizes
        memcpy0.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        ret = llvm.ReturnOp.create()
        body_block.add_ops([
            wrapped, data_ptr_ptr, data_ptr, data_size_fn, call, data_size, threshold, small_struct,
            source, false, memcpy0, ret
        ])

        func_op = llvm.FuncOp(op.meth_name.data, ftype, body=body, linkage=llvm.LinkageAttr("external"))
        rewriter.replace_matched_op(func_op)

class LowerTypeAccessorDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TypeAccessorDefOp, rewriter: PatternRewriter):
        body_block = Block([])
        body = Region([body_block])
        data_ptr = body_block.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        ftype = ([llvm.LLVMPointerType.opaque()], [llvm.LLVMPointerType.opaque()])
        if op.id_hierarchy:
            return_ptr = ParameterizationOp.make([], op.id_hierarchy, op.name_hierarchy, op.region_counts)
            ret = func.Return(return_ptr.results[0])
            body.block.add_ops([return_ptr, ret])
            func_op = func.FuncOp(name=op.meth_name.data, function_type=ftype, region=body)
            rewriter.replace_matched_op(func_op)
            return
        gep = llvm.GEPOp(data_ptr, [op.offset.value.data], pointee_type=llvm.LLVMPointerType.opaque())
        load = llvm.CallOp("invariant_load", gep.results[0], return_type=llvm.LLVMPointerType.opaque())
        ret = func.Return(load.results[0])
        body.block.add_ops([gep, load, ret])
        func_op = func.FuncOp(name=op.meth_name.data, function_type=ftype, region=body)
        rewriter.replace_matched_op(func_op)



class LowerGetRegion(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GetRegionOp, rewriter: PatternRewriter):
        fat_base = FatPtr.basic("").base_typ()
        attr_dict = {"vtable_bytes":op.vtable_bytes, "offset":op.offset}
        getter = FieldAccessOp.create(operands=[op.fat_ptr], attributes=attr_dict, result_types=[llvm.LLVMPointerType.opaque()])
        unwrapped = UnwrapOp.create(operands=[op.fat_ptr], result_types=[fat_base])
        call = llvm.CallIndirectOp(getter.results[0], unwrapped.results[0], return_type=llvm.LLVMPointerType.opaque())
        call.properties["no_unwind"] = UnitAttr()
        call.properties["will_return"] = UnitAttr()
        # Generated region getters only follow fields or load an existing handle.
        call.properties["memory_effects"] = llvm.MemEffectsAttr("other = read, argMem = read, inaccessibleMem = none")
        rewriter.inline_block_before_matched_op(Block([getter, unwrapped]))
        rewriter.replace_matched_op(call)


class LowerCall(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: FunctionCallOp, rewriter: PatternRewriter):
        debug_code(op)
        result_types = [] if op.ret_type == llvm.LLVMVoidType() else [op.ret_type]
        
        ftype = FunctionType.from_lists([arg.type for arg in op.args], result_types)
        f_ptr = AddrOfOp.from_string(op.func_name.data)
        rewriter.insert_op_before_matched_op(f_ptr)
        laundered = builtin.UnrealizedConversionCastOp(operands=[f_ptr.results[0]], result_types=[ftype])
        call_indirect = func.CallIndirect(laundered.results[0], [*op.args], result_types)
        rewriter.insert_op_before_matched_op(laundered)
        fat_base = FatPtr.basic("").base_typ()
        if(op.ret_type == llvm.LLVMVoidType()):
            rewriter.replace_matched_op(call_indirect)
            return
        rewriter.insert_op_before_matched_op(call_indirect)
        wrap = WrapOp.make(call_indirect.results[0])
        rewriter.replace_matched_op(wrap)
        debug_code(op)

def do_lowering(module: ModuleOp) -> ModuleOp:
    ctx = MLContext()
    LowerHi().apply(ctx, module)
    LowerTypes().apply(ctx, module)
    LowerControlFlow().apply(ctx, module)
    LowerMid().apply(ctx, module)
    return module
