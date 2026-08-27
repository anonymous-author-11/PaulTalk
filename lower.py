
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
from xdsl.traits import SymbolTable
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
import random

TBAATagAttr = UnregisteredAttr.with_name_and_type("llvm.tbaa_tag", False)
BUFFER_TBAA_ROOT = '#llvm.tbaa_root<id = "PaulTalk storage">'
BUFFER_HEADER_TYPE = f'#llvm.tbaa_type_desc<id = "PaulTalk buffer header", members = {{<{BUFFER_TBAA_ROOT}, 0>}}>'
BUFFER_PAYLOAD_TYPE = f'#llvm.tbaa_type_desc<id = "PaulTalk buffer payload", members = {{<{BUFFER_TBAA_ROOT}, 0>}}>'
BUFFER_HEADER_TAG = f"base_type = {BUFFER_HEADER_TYPE}, access_type = {BUFFER_HEADER_TYPE}, offset = 0"
BUFFER_PAYLOAD_TAG = f"base_type = {BUFFER_PAYLOAD_TYPE}, access_type = {BUFFER_PAYLOAD_TYPE}, offset = 0"
BUFFER_HEADER_TBAA = ArrayAttr([TBAATagAttr("llvm.tbaa_tag", False, False, BUFFER_HEADER_TAG)])
BUFFER_PAYLOAD_TBAA = ArrayAttr([TBAATagAttr("llvm.tbaa_tag", False, False, BUFFER_PAYLOAD_TAG)])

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
        walker = PatternRewriteWalker(
            GreedyRewritePatternApplier([
                LowerReabstract(),
                LowerTupleCast(),
                LowerCast(),
                LowerIntToFloat(),
                LowerWidenInt(),
                LowerArithmetic(),
                LowerLogical(),
                LowerComparison()
            ]),
            apply_recursively=True
        )
        walker.rewrite_module(op)

class LowerTypes(ModulePass):
    name = "lower-types"

    def __init__(self):
        self.context = MLContext()
        self.context.load_dialect(llvm.LLVM)

    def apply(self, ctx: MLContext, op: ModuleOp) -> None:
        walker = PatternRewriteWalker(
            GreedyRewritePatternApplier([
                LowerInteger(),
                LowerBool(),
                LowerFloat(),
                LowerNil(),
                LowerFatPtr(),
                LowerAny(),
                LowerReifiedType(),
                LowerTuple(),
                LowerTypeParam(),
                LowerCoroutine(),
                LowerFunction(),
                LowerBuffer(),
                LowerUnion(),
                LowerIntersection()
            ]),
            apply_recursively=True
        )
        walker.rewrite_module(op)

class LowerControlFlow(ModulePass):
    name = "lower-control-flow"

    def __init__(self):
        self.context = MLContext()
        self.context.load_dialect(llvm.LLVM)

    def apply(self, ctx: MLContext, op: ModuleOp) -> None:
        patterns = [
            LowerMain(),
            LowerIf(),
            LowerWhile(),
            LowerBreak(),
            LowerContinue(),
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
            LowerFuncDef(),
            LowerGetterDef(),
            LowerSetterDef(),
            LowerAccessorDef(),
            LowerTypeAccessorDef(),
            LowerFieldAccess(),
            LowerGetField(),
            LowerGetRegion(),
            LowerGetHiddenRegion(),
            LowerSetField(),
            LowerGetTypeField(),
            LowerRegionOfBuffer(),
            LowerArgPasser(),
            LowerBufferFiller(),
            LowerCheckFlag(),
            LowerParameterization(),
            LowerPrint(),
            LowerTypeDef(),
            LowerTypeIntegersTable(),
            LowerTypePtrsTable(),
            LowerVtable(),
            LowerHashTable(),
            LowerOffsetTable(),
            LowerLiteral(),
            LowerDataSizeDef(),
            LowerBoxDef(),
            LowerBoxUnionDef(),
            LowerNew(),
            LowerUnboxDef(),
            LowerFormat(),
            LowerSnprintf(),
            #LowerDataSize(),
            #LowerSize(),
            LowerCreateBuffer(),
            #LowerParameterizationIndexation(),
            #LowerParameterizationsArray(),
            #LowerGlobalFptr(),
            #LowerUtilsAPI(),
            #LowerSetFlag(),
            #LowerBox(),
            #LowerFromBuffer()
            #LowerCall(),
            #LowerFPtrCall(),
            #LowerNarrow(),
            #LowerPlaceIntoBuffer(),
            #LowerCreateTuple(),
            #LowerCoroYield(),
            #LowerCoroCall(),
            #LowerPrelude(),
            #LowerPrintfDecl(),
            #LowerPrintF(),
            #LowerUnbox(),
            #LowerToFatPtr(),
            #LowerCoroCreate(),
            #LowerReUnionize(),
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
            #LowerCoroGetResult(),
            #LowerCoroSetResult(),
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
        to_typ = op.to_typ
        from_typ = op.from_typ
        operand = op.operand
        attr_dict = {
            "from_typ":from_typ.base_typ(),"to_typ":to_typ.base_typ(),"from_typ_name":from_typ.symbol(), "to_typ_name":to_typ.symbol()
        }

        type_param_base = TypeParameter.make("", "").base_typ()
        tp_like = lambda t: t.base_typ() == type_param_base or t.base_typ() == Union.from_list([FatPtr.basic("")]).base_typ()
        should_box = (isinstance(to_typ, TypeParameter) or is_named_fatptr(to_typ, "Object")) and (not isinstance(from_typ, FatPtr)) and not tp_like(from_typ)
        should_unbox = (isinstance(from_typ, TypeParameter) or is_named_fatptr(from_typ, "Object")) and (not isinstance(to_typ, FatPtr)) and not tp_like(to_typ)
        
        if should_box:
            attr_dict["from_typ_size"] = IntegerAttr.from_int_and_width(type_size(from_typ), 32)
            box_op = BoxOp.create(operands=[operand], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(box_op)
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
        
        if isinstance(to_typ, FatPtr) or isinstance(to_typ, TypeParameter):
            to_fat_ptr_op = ToFatPtrOp.create(operands=[operand], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(to_fat_ptr_op)
            return 

        same_type = from_typ.base_typ() == to_typ.base_typ()
        from_union = isinstance(from_typ, Union) or isinstance(from_typ, TypeParameter)
        to_union = isinstance(to_typ, Union)

        if same_type or (isinstance(from_typ, FatPtr) and to_union):
            cast_op = builtin.UnrealizedConversionCastOp.create(operands=[operand], result_types=[to_typ])
            rewriter.replace_matched_op(cast_op)
            return 

        is_tuple_cast = isinstance(from_typ, Tuple) and isinstance(to_typ, Tuple)
        if is_tuple_cast:
            tuple_cast_op = TupleCastOp.make(operand, from_typ, to_typ)
            rewriter.replace_matched_op(tuple_cast_op)
            return 
        
        if from_union and to_union:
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

        if from_integer and to_typ == Float():
            attr_dict = {"from_typ":op.from_typ, "to_typ":op.to_typ}
            to_float_op = IntToFloatOp.create(operands=[operand], result_types=[to_typ], attributes=attr_dict)
            rewriter.replace_matched_op(to_float_op)
            return 

        raise Exception(f"cast from {from_typ} to {to_typ} not accounted for")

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
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ReabstractOp, rewriter: PatternRewriter):

        from_typ = op.from_typ
        to_typ = op.to_typ
        operand = op.operand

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
        fptr = f_block.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        operands = [fptr, *[x.results[0] for x in unwraps]]
        call = FPtrCallOp.create(operands=operands, attributes=attr_dict, result_types=result_types)
        frame = None
        output_regions = []
        if op.output_region_map:
            output_regions = [OutputRegionOp.make(index) for index in op.output_region_map.as_tuple()]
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
        dict_ary = ArrayAttr([DictionaryAttr({"llvm.nest":UnitAttr()}), *[DictionaryAttr({}) for arg in to_typ.param_types.data]])
        func_def = func.FuncOp(wrapper_name, FunctionType.from_lists([t.base_typ() for t in to_typ.param_types.data], ret_type), f_body, arg_attrs=dict_ary)
        top_level = get_parent_module(op)
        rewriter.insert_op_before(func_def, top_level.body.block.first_op)

        tramp_type = llvm.LLVMArrayType.from_size_and_type(24, IntegerType(8))
        tramp = MallocOp.build(operands=[op.region], attributes={"typ":tramp_type}, result_types=[llvm.LLVMPointerType.opaque()])
        anoint = AnointTrampolineOp.create(operands=[tramp.results[0]])
        wrapper = AddrOfOp.from_string(wrapper_name)
        fptr = llvm.LoadOp(operand, llvm.LLVMPointerType.opaque())
        init_trampoline = llvm.CallIntrinsicOp(
            "llvm.init.trampoline",
            [[tramp.results[0], wrapper.results[0], fptr.results[0]]], 
            []
        )
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [3, 0])
        init_trampoline.properties["operandSegmentSizes"] = operandSegmentSizes
        init_trampoline.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        
        adjust_trampoline = llvm.CallOp("adjust_trampoline", tramp.results[0], return_type=llvm.LLVMPointerType.opaque())
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [1, 0])
        adjust_trampoline.properties["operandSegmentSizes"] = operandSegmentSizes
        adjust_trampoline.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        alloca = AllocateOp.make(llvm.LLVMPointerType.opaque())
        store = llvm.StoreOp(adjust_trampoline.results[0], alloca.results[0])
        invariant0 = InvariantOp.make(tramp.results[0], 24)
        
        rewriter.inline_block_before_matched_op(Block([tramp, anoint, wrapper, fptr, init_trampoline, adjust_trampoline]))
        rewriter.inline_block_after_matched_op(Block([store, invariant0]))
        rewriter.replace_matched_op(alloca)

class LowerTupleCast(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TupleCastOp, rewriter: PatternRewriter):
        to_typ = op.to_typ
        from_typ = op.from_typ
        conversion = builtin.UnrealizedConversionCastOp.create(operands=[op.operand], result_types=[llvm.LLVMPointerType.opaque()])
        alloca = AllocateOp.create(attributes={"typ":to_typ.base_typ()}, result_types=[llvm.LLVMPointerType.opaque()])
        from_geps = [llvm.GEPOp(conversion.results[0], [0, i], pointee_type=from_typ.base_typ()) for (i, t) in enumerate(from_typ.types)]
        to_geps = [llvm.GEPOp(alloca.results[0], [0, i], pointee_type=to_typ.base_typ()) for (i, t) in enumerate(to_typ.types.data)]
        casts = [CastOp.make(from_geps[i].results[0], a, b) for (i, (a, b)) in enumerate(zip(from_typ.types.data, to_typ.types.data))]
        memcpys = [MemCpyOp.make(casts[i].results[0], to_geps[i].results[0], to_typ.types.data[i]) for (i, t) in enumerate(to_typ.types.data)]
        rewriter.inline_block_before_matched_op(Block([conversion, *from_geps, *casts]))
        rewriter.inline_block_after_matched_op(Block([*to_geps, *memcpys]))
        rewriter.replace_matched_op(alloca)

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

class LowerArithmetic(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: hi.ArithmeticOp, rewriter: PatternRewriter):
        lhs = UnwrapOp.create(operands=[op.lhs], result_types=[op.lhs_type.base_typ()])
        rhs = UnwrapOp.create(operands=[op.rhs], result_types=[op.rhs_type.base_typ()])
        rewriter.inline_block_before_matched_op(Block([lhs, rhs]))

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
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CheckFlagOp, rewriter: PatternRewriter):

        vptr = llvm.LoadOp(op.ptr, llvm.LLVMPointerType.opaque())
        vptr_int = llvm.PtrToIntOp(vptr.results[0], IntegerType(64))
        if op.parameterization:
            candidate_ptr = llvm.LoadOp(op.parameterization, llvm.LLVMPointerType.opaque())
        else:
            candidate_ptr = AddrOfOp.from_stringattr(op.typ_name)
        candidate = llvm.PtrToIntOp(candidate_ptr.results[0], IntegerType(64))

        if op.typ_name.data in builtin_types.keys() and op.typ_name.data not in ["nil_typ", "any_typ"]:
            eq = mid.ComparisonOp.make(vptr_int.results[0], candidate.results[0], "EQ")
            rewriter.inline_block_before_matched_op(Block([vptr, vptr_int, candidate_ptr, candidate, eq]))
            wrap = WrapOp.make(eq.results[0])
            rewriter.replace_matched_op(wrap)
            return

        if op.typ_name.data == "nil_typ":
            eq = mid.ComparisonOp.make(vptr_int.results[0], candidate.results[0], "EQ")
            zero = llvm.ZeroOp.create(result_types=[IntegerType(64)])
            extra_cmp = mid.ComparisonOp.make(vptr_int.results[0], zero.results[0], "EQ")
            either = arith.OrI(eq.results[0], extra_cmp.results[0])
            rewriter.inline_block_before_matched_op(Block([vptr, vptr_int, candidate_ptr, candidate, eq, zero, extra_cmp, either]))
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

        rewriter.inline_block_before_matched_op(Block([
            vptr, vptr_int, candidate_ptr, candidate,
            prime_ptr, tbl_size_ptr, subtype_test_ptr, hash_tbl_ptr_ptr,prime, tbl_size, subtype_test, wrapper, hash_tbl_ptr,
            cand_id, laundered, call
        ]))

        wrap = WrapOp.make(call.results[0])
        
        rewriter.replace_matched_op(wrap)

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

class LowerCreateBuffer(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CreateBufferOp, rewriter: PatternRewriter):
        type_size = TypeSizeOp.create(attributes={"typ":op.typ}, result_types=[IntegerType(64)])
        load = llvm.LoadOp(op.size, IntegerType(32))
        load_64 = arith.ExtSIOp(load.results[0], IntegerType(64))
        alloca = AllocateOp.make(llvm.LLVMPointerType.opaque())
        malloc_size = arith.Muli(load_64.results[0], type_size.results[0])
        region_ops, region = region_value(op.region)
        word_size = llvm.ConstantOp(IntegerAttr.from_int_and_width(8, 64), IntegerType(64))
        allocation_size = arith.Addi(malloc_size.results[0], word_size.results[0])
        malloc = allocation_call(region, allocation_size.results[0])
        store_region = llvm.StoreOp(region, malloc.results[0])
        store_region.attributes["tbaa"] = BUFFER_HEADER_TBAA
        payload = llvm.GEPOp(malloc.results[0], [8], pointee_type=IntegerType(8))
        store = llvm.StoreOp(payload.results[0], alloca.results[0])
        buffer_ops = [malloc, store_region, payload, store]
        
        # fill uninitialized memory with zeroes
        #false = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1))
        #zero = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 8), IntegerType(8))
        #args = [malloc.results[0], zero.results[0], malloc_size.results[0], false.results[0]]
        #declare void @llvm.memset.inline.p0.p0.i64(ptr <dest>, i8 <val>, i64 <len>, i1 <isvolatile>)
        #memset = llvm.CallIntrinsicOp("llvm.memset.inline.p0.p0.i64", [args], [])
        #operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [4, 0])
        #memset.properties["operandSegmentSizes"] = operandSegmentSizes
        #memset.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])

        rewriter.inline_block_before_matched_op(Block([type_size, load, load_64, malloc_size, word_size, allocation_size, *region_ops]))
        rewriter.inline_block_after_matched_op(Block(buffer_ops))
        #rewriter.inline_block_after_matched_op(Block([false, zero, memset]))
        rewriter.replace_matched_op(alloca)

class LowerRegionOfBuffer(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: RegionOfBufferOp, rewriter: PatternRewriter):
        payload = llvm.LoadOp(op.buffer, llvm.LLVMPointerType.opaque())
        header = llvm.GEPOp(payload.results[0], [-8], pointee_type=IntegerType(8))
        region = llvm.LoadOp(header.results[0], llvm.LLVMPointerType.opaque())
        region.attributes["invariant"] = UnitAttr()
        region.attributes["tbaa"] = BUFFER_HEADER_TBAA
        rewriter.inline_block_before_matched_op(Block([payload, header]))
        rewriter.replace_matched_op(region)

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
            rewriter.replace_matched_op(addr_of)
            return

        # if the parameterization is an unresolved type parameter, just return the corresponding op argument
        id = op.id_hierarchy.data[0]
        if isinstance(id, IntegerAttr):
            corresponding_type_arg = op.args[id.value.data]
            cast = builtin.UnrealizedConversionCastOp(operands=[corresponding_type_arg], result_types=[llvm.LLVMPointerType.opaque()])
            rewriter.replace_matched_op(cast)
            return

        # determine if should be static global or malloc
        # "subtype" in name.data means that one of the nested types is an unresolved type parameter
        # parameterizations involving unresolved type parameters require dynamic allocations
        needs_dynamic_allocation = "subtype" in name.data
        typ = llvm.LLVMArrayType.from_size_and_type(len(op.name_hierarchy.data) + 1, llvm.LLVMPointerType.opaque())

        if needs_dynamic_allocation:
            malloc = MallocOp.create(attributes={"typ":typ}, result_types=[llvm.LLVMPointerType.opaque()])
            addr_of = AddrOfOp.from_stringattr(id)
            store = llvm.StoreOp(addr_of.results[0], malloc.results[0])
            rewriter.inline_block_after_matched_op(Block([addr_of, store]))
            null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
            gep = llvm.GEPOp(malloc.results[0], [0, len(op.name_hierarchy.data)], pointee_type=typ)
            store = llvm.StoreOp(null.results[0], gep.results[0])
            invariant = InvariantOp.make(malloc.results[0], 8 * len(op.id_hierarchy.data))
            rewriter.inline_block_after_matched_op(Block([null, gep, store, invariant]))
            for i, id_i in enumerate(op.id_hierarchy.data):
                if i == 0: continue
                parameterization = ParameterizationOp.make(op.args, id_i, op.name_hierarchy.data[i])
                gep = llvm.GEPOp(malloc.results[0], [0, i], pointee_type=typ)
                store = llvm.StoreOp(parameterization.results[0], gep.results[0])
                rewriter.inline_block_after_matched_op(Block([parameterization, gep, store]))
            rewriter.replace_matched_op(malloc)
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
        id = op.id_hierarchy.data[0]
        addr_of = AddrOfOp.from_stringattr(id)
        ary = llvm.InsertValueOp(dense_ary, ary.results[0], addr_of.results[0])
        glob_block.add_ops([addr_of, ary])
        for i, id_i in enumerate(op.id_hierarchy.data):
            if i == 0: continue
            dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [i])
            parameterization = ParameterizationOp.make([], id_i, op.name_hierarchy.data[i])
            ary = llvm.InsertValueOp(dense_ary, ary.results[0], parameterization.results[0])
            glob_block.add_ops([parameterization, ary])
        null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [len(op.id_hierarchy.data)])
        ary = llvm.InsertValueOp(dense_ary, ary.results[0], null.results[0])
        ret = llvm.ReturnOp.create(operands=[ary.results[0]])
        glob_block.add_ops([null, ary, ret])
        glob_region = Region([glob_block])
        glob.regions = (glob_region,)
        glob_region.parent = glob
        rewriter.insert_op_before(glob, module.body.block.first_op)
        final_addr = AddrOfOp.from_stringattr(name)
        rewriter.replace_matched_op(final_addr)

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

class LowerUtilsAPI(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: UtilsAPIOp, rewriter: PatternRewriter):
        func_type = llvm.LLVMFunctionType([IntegerType(64)], llvm.LLVMPointerType.opaque())
        full_func = llvm.FuncOp("bump_malloc", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([], llvm.LLVMVoidType())
        full_func = llvm.FuncOp("setup_landing_pad", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque()], llvm.LLVMVoidType())
        full_func = llvm.FuncOp("anoint_trampoline", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque()], llvm.LLVMPointerType.opaque())
        full_func = llvm.FuncOp("coroutine_create", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque()], llvm.LLVMVoidType())
        full_func = llvm.FuncOp("arg_passer", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque()], llvm.LLVMVoidType())
        full_func = llvm.FuncOp("arg_buffer_filler", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque()], llvm.LLVMVoidType())
        full_func = llvm.FuncOp("coroutine_yield", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([], llvm.LLVMPointerType.opaque())
        full_func = llvm.FuncOp("get_current_coroutine", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque()], llvm.LLVMVoidType())
        full_func = llvm.FuncOp("set_offset", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType(
            [
                llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque(),
                IntegerType(32), IntegerType(64), IntegerType(64), llvm.LLVMPointerType.opaque()
            ],
            IntegerType(32)
        )
        full_func = llvm.FuncOp("least_upper_bound", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType(
            [IntegerType(64), IntegerType(64), IntegerType(64), IntegerType(64), llvm.LLVMPointerType.opaque()],
            IntegerType(1)
        )
        full_func = llvm.FuncOp("subtype_test", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType(
            [llvm.LLVMPointerType.opaque(), IntegerType(64), IntegerType(64), IntegerType(64), IntegerType(64), llvm.LLVMPointerType.opaque()],
            IntegerType(1)
        )
        full_func = llvm.FuncOp("subtype_test_wrapper", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.insert_op_before_matched_op(full_func)
        func_type = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque()], llvm.LLVMVoidType())
        full_func = llvm.FuncOp("coroutine_call", func_type, linkage=llvm.LinkageAttr("external"))
        rewriter.replace_matched_op(full_func)

class LowerCoroCreate(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroCreateOp, rewriter: PatternRewriter):
        alloca_size = llvm.ConstantOp(llvm.IntegerAttr.from_int_and_width(1, 32), llvm.IntegerType(32))
        alloca = llvm.AllocaOp(alloca_size.results[0], elem_type=llvm.LLVMPointerType.opaque(), alignment=0)
        func_ptr = llvm.LoadOp(op.func, llvm.LLVMPointerType.opaque())
        arg_passer = AddrOfOp.from_symbol(op.arg_passer)
        arg_buffer_filler = AddrOfOp.from_symbol(op.buffer_filler)
        ftype = FunctionType.from_lists([llvm.LLVMPointerType.opaque(), *[arg.type for arg in op.args]], [])
        laundered = builtin.UnrealizedConversionCastOp.create(operands=[arg_buffer_filler.results[0]], result_types=[ftype])
        args = [func_ptr.results[0], arg_passer.results[0]]
        call = llvm.CallOp("coroutine_create", *args, return_type=llvm.LLVMPointerType.opaque())
        fill = func.CallIndirect(laundered.results[0], [call.results[0], *op.args], [])
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        store = llvm.StoreOp(call.results[0], alloca.results[0])
        rewriter.inline_block_after_matched_op(Block([func_ptr, arg_passer, arg_buffer_filler, laundered, call, fill, store]))
        rewriter.insert_op_before_matched_op(alloca_size)
        rewriter.replace_matched_op(alloca)

class LowerCoroGetResult(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroGetResultOp, rewriter: PatternRewriter):
        buf_type = llvm.LLVMArrayType.from_size_and_type(3, llvm.LLVMPointerType.opaque())
        type_list = [llvm.LLVMPointerType.opaque(), buf_type, llvm.LLVMPointerType.opaque(), IntegerType(1), op.result.type]
        coro_struct = llvm.LLVMStructType.from_type_list(type_list)
        gep = llvm.GEPOp(op.coro, [0, 4], pointee_type=coro_struct)
        unwrap = UnwrapOp.create(operands=[gep.results[0]], result_types=[op.result.type])
        rewriter.insert_op_before_matched_op(gep)
        rewriter.replace_matched_op(unwrap)

class LowerCoroSetResult(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroSetResultOp, rewriter: PatternRewriter):
        buf_type = llvm.LLVMArrayType.from_size_and_type(3, llvm.LLVMPointerType.opaque())
        type_list = [llvm.LLVMPointerType.opaque(), buf_type, llvm.LLVMPointerType.opaque(), IntegerType(1), op.value.type]
        coro_struct = llvm.LLVMStructType.from_type_list(type_list)
        gep = llvm.GEPOp(op.coro, [0, 4], pointee_type=coro_struct)
        wrap = WrapOp.make(op.value)
        memcpy = MemCpyOp.make(wrap.results[0], gep.results[0])
        rewriter.inline_block_before_matched_op(Block([gep, wrap]))
        rewriter.replace_matched_op(memcpy)

class LowerCoroCall(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: CoroCallOp, rewriter: PatternRewriter):
        load = llvm.LoadOp(op.coro, llvm.LLVMPointerType.opaque())
        rewriter.insert_op_before_matched_op(load)
        if op.value:
            set_result = CoroSetResultOp.create(operands=[load.results[0], op.value])
            rewriter.insert_op_before_matched_op(set_result)
        call = llvm.CallOp("coroutine_call", load.results[0])
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [1, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        if not op.result:
            rewriter.replace_matched_op(call)
            return
        get_result = CoroGetResultOp.create(operands=[load.results[0]], result_types=[op.result.type])
        rewriter.insert_op_before_matched_op(call)
        rewriter.replace_matched_op(get_result)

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
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [0, 0])
        current_coro = llvm.CallOp("get_current_coroutine", return_type=llvm.LLVMPointerType.opaque())
        current_coro.properties["operandSegmentSizes"] = operandSegmentSizes
        current_coro.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        rewriter.insert_op_before_matched_op(current_coro)
        if op.value:
            set_result = CoroSetResultOp.create(operands=[current_coro.results[0], op.value])
            rewriter.insert_op_before_matched_op(set_result)
        call = llvm.CallOp("coroutine_yield", current_coro.results[0])
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [1, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        if not op.result:
            rewriter.replace_matched_op(call)
            return
        get_result = CoroGetResultOp.create(operands=[current_coro.results[0]], result_types=[op.result.type])
        rewriter.insert_op_before_matched_op(call)
        rewriter.replace_matched_op(get_result)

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
            rewriter.inline_block_after_matched_op(Block([gep0, memcpy, vptr, store0, set_offset]))
            rewriter.replace_matched_op(alloca)
            return
        malloc = MallocOp.create(attributes={"typ":op.from_typ}, result_types=[llvm.LLVMPointerType.opaque()])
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
        smaller = op.from_typ if sum(x.bitwidth for x in op.from_typ.types.data[1:]) < sum(x.bitwidth for x in op.from_typ.types.data[1:]) else op.to_typ
        alloca = AllocateOp.make(op.to_typ)
        memcpy = MemCpyOp.make(op.operand, alloca.results[0], smaller)
        rewriter.inline_block_after_matched_op(Block([memcpy]))
        rewriter.replace_matched_op(alloca)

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

class LowerTypeIntegersTable(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TypeIntegersTableOp, rewriter: PatternRewriter):

        first_tbl_type = llvm.LLVMArrayType.from_size_and_type(3, IntegerType(64))
        first_tbl = llvm.UndefOp(first_tbl_type)
        rewriter.insert_op_before_matched_op(first_tbl)

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        hashid = llvm.ConstantOp(op.hash_id, IntegerType(64))
        first_tbl = llvm.InsertValueOp(dense_ary, first_tbl.results[0], hashid.results[0])
        rewriter.inline_block_before_matched_op(Block([hashid, first_tbl]))

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
        hash_coef = llvm.ConstantOp(op.prime, IntegerType(64))
        first_tbl = llvm.InsertValueOp(dense_ary, first_tbl.results[0], hash_coef.results[0])
        rewriter.inline_block_before_matched_op(Block([hash_coef, first_tbl]))

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [2])
        tbl_size = llvm.ConstantOp(op.tbl_size, IntegerType(64))
        first_tbl = llvm.InsertValueOp(dense_ary, first_tbl.results[0], tbl_size.results[0])
        rewriter.insert_op_before_matched_op(tbl_size)

        rewriter.replace_matched_op(first_tbl)

class LowerTypePtrsTable(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TypePtrsTableOp, rewriter: PatternRewriter):
        second_tbl_type = llvm.LLVMArrayType.from_size_and_type(7, llvm.LLVMPointerType.opaque())

        second_tbl = llvm.UndefOp(second_tbl_type)
        rewriter.insert_op_before_matched_op(second_tbl)

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        subtype_test = AddrOfOp.from_stringattr(op.subtype_test)
        second_tbl = llvm.InsertValueOp(dense_ary, second_tbl.results[0], subtype_test.results[0])
        rewriter.inline_block_before_matched_op(Block([subtype_test, second_tbl]))

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
        hashtbl = AddrOfOp.from_stringattr(op.hash_tbl)
        second_tbl = llvm.InsertValueOp(dense_ary, second_tbl.results[0], hashtbl.results[0])
        rewriter.inline_block_before_matched_op(Block([hashtbl, second_tbl]))

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [2])
        offset_tbl = AddrOfOp.from_stringattr(op.offset_tbl)
        second_tbl = llvm.InsertValueOp(dense_ary, second_tbl.results[0], offset_tbl.results[0])
        rewriter.inline_block_before_matched_op(Block([offset_tbl, second_tbl]))

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [3])
        data_size_fn = AddrOfOp.from_stringattr(op.data_size_fn)
        second_tbl = llvm.InsertValueOp(dense_ary, second_tbl.results[0], data_size_fn.results[0])
        rewriter.inline_block_before_matched_op(Block([data_size_fn, second_tbl]))

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [4])
        box_fn = AddrOfOp.from_stringattr(op.box_fn)
        second_tbl = llvm.InsertValueOp(dense_ary, second_tbl.results[0], box_fn.results[0])
        rewriter.inline_block_before_matched_op(Block([box_fn, second_tbl]))

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [5])
        unbox_fn = AddrOfOp.from_stringattr(op.unbox_fn)
        second_tbl = llvm.InsertValueOp(dense_ary, second_tbl.results[0], unbox_fn.results[0])
        rewriter.inline_block_before_matched_op(Block([unbox_fn, second_tbl]))

        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [6])
        size_fn = AddrOfOp.from_stringattr(op.size_fn)
        second_tbl = llvm.InsertValueOp(dense_ary, second_tbl.results[0], size_fn.results[0])
        rewriter.inline_block_before_matched_op(Block([size_fn]))

        rewriter.replace_matched_op(second_tbl)

class LowerVtable(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: VtableOp, rewriter: PatternRewriter):
        third_tbl_type = llvm.LLVMArrayType.from_size_and_type(len(op.methods.data), llvm.LLVMPointerType.opaque())
        third_tbl = llvm.UndefOp(third_tbl_type)

        for i, method_attr in enumerate(op.methods.data):
            rewriter.insert_op_before_matched_op(third_tbl)
            dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [i])

            if isinstance(method_attr, SymbolRefAttr):
                addr_of = AddrOfOp.from_symbol(method_attr)
                third_tbl = llvm.InsertValueOp(dense_ary, third_tbl.results[0], addr_of.results[0])
                rewriter.insert_op_before_matched_op(addr_of)
                continue
            offset = llvm.ConstantOp(method_attr, IntegerType(64))
            offset_ptr = llvm.IntToPtrOp(offset.results[0])
            third_tbl = llvm.InsertValueOp(dense_ary, third_tbl.results[0], offset_ptr.results[0])
            rewriter.inline_block_before_matched_op(Block([offset, offset_ptr]))

        rewriter.replace_matched_op(third_tbl)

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

class LowerTypeDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TypeDefOp, rewriter: PatternRewriter):

        first_tbl_type = llvm.LLVMArrayType.from_size_and_type(3, IntegerType(64))
        second_tbl_type = llvm.LLVMArrayType.from_size_and_type(7, llvm.LLVMPointerType.opaque())
        third_tbl_type = llvm.LLVMArrayType.from_size_and_type(len(op.methods.data), llvm.LLVMPointerType.opaque())
        vtbl_type = llvm.LLVMStructType.from_type_list([first_tbl_type, second_tbl_type, third_tbl_type])
        
        vtable_block = Block([])
        vtable: IRDLOperation = llvm.UndefOp(vtbl_type)
        vtable_block.add_op(vtable)

        tbl_size = IntegerAttr.from_int_and_width(len(op.hash_tbl) - 1, 64)
        attr_dict = {"hash_id":op.hash_id,"prime":op.prime,"tbl_size":tbl_size}
        first_tbl = TypeIntegersTableOp.create(attributes=attr_dict, result_types=[first_tbl_type])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        vtable = llvm.InsertValueOp(dense_ary, vtable.results[0], first_tbl.results[0])
        vtable_block.add_ops([first_tbl, vtable])

        attr_dict = {
            "subtype_test":StringAttr("subtype_test"), "hash_tbl":StringAttr(op.class_name.data + "_hashtbl"),
            "offset_tbl":StringAttr(op.class_name.data + "_offset_tbl"), "base_typ":op.base_typ,
            "data_size_fn":op.data_size_fn, "box_fn":op.box_fn, "unbox_fn":op.unbox_fn, "size_fn":op.size_fn
        }
        second_tbl = TypePtrsTableOp.create(attributes=attr_dict, result_types=[second_tbl_type])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
        vtable = llvm.InsertValueOp(dense_ary, vtable.results[0], second_tbl.results[0])
        vtable_block.add_ops([second_tbl, vtable])

        third_tbl = VtableOp.create(attributes={"methods":op.methods}, result_types=[third_tbl_type])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [2])
        vtable = llvm.InsertValueOp(dense_ary, vtable.results[0], third_tbl.results[0])
        vtable_block.add_ops([third_tbl, vtable, llvm.ReturnOp.create(operands=[vtable.results[0]])])

        class_glob = GlobalOp(
            sym_name=op.class_name,
            global_type=vtbl_type,
            linkage=llvm.LinkageAttr("external"),
            constant=True
        )
        class_glob.regions = (Region([vtable_block]),)

        rewriter.insert_op_before_matched_op(HashTableOp.create(attributes={"tbl":op.hash_tbl,"class_name":op.class_name}))
        rewriter.insert_op_before_matched_op(OffsetTableOp.create(attributes={"tbl":op.offset_tbl,"class_name":op.class_name}))
        rewriter.replace_matched_op(class_glob)

class LowerHashTable(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: HashTableOp, rewriter: PatternRewriter):
        tbl_typ = llvm.LLVMArrayType.from_size_and_type(len(op.tbl.data), llvm.LLVMPointerType.opaque())

        class_tbl = GlobalOp(
            sym_name=op.class_name.data + "_hashtbl",
            global_type=tbl_typ,
            linkage=llvm.LinkageAttr("external"),
            constant=True
        )

        tbl_block = Block([])
        tbl: IRDLOperation = llvm.UndefOp(tbl_typ)
        tbl_block.add_op(tbl)
        for i in range(len(op.tbl.data)):
            dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [i])
            if isinstance(op.tbl.data[i], SymbolRefAttr):
                symbol = AddrOfOp.from_symbol(op.tbl.data[i])
                tbl = llvm.InsertValueOp(dense_ary, tbl.results[0], symbol.results[0])
                tbl_block.add_ops([symbol, tbl])
                continue
            zero = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
            tbl = llvm.InsertValueOp(dense_ary, tbl.results[0], zero.results[0])
            tbl_block.add_ops([zero, tbl])
        tbl_block.add_op(llvm.ReturnOp.create(operands=[tbl.results[0]]))
        class_tbl.regions = (Region([tbl_block]),)
        
        rewriter.replace_matched_op(class_tbl)

class LowerOffsetTable(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: OffsetTableOp, rewriter: PatternRewriter):
        tbl_typ = llvm.LLVMArrayType.from_size_and_type(len(op.tbl.data), IntegerType(32))

        class_tbl = GlobalOp(
            sym_name=op.class_name.data + "_offset_tbl",
            global_type=tbl_typ,
            linkage=llvm.LinkageAttr("external"),
            constant=True
        )

        tbl_block = Block([])
        tbl: IRDLOperation = llvm.UndefOp(tbl_typ)
        tbl_block.add_op(tbl)
        for i in range(len(op.tbl.data)):
            dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [i])
            lit = llvm.ConstantOp(op.tbl.data[i], IntegerType(32))
            tbl = llvm.InsertValueOp(dense_ary, tbl.results[0], lit.results[0])
            tbl_block.add_ops([lit, tbl])
        tbl_block.add_op(llvm.ReturnOp.create(operands=[tbl.results[0]]))
        class_tbl.regions = (Region([tbl_block]),)
        
        rewriter.replace_matched_op(class_tbl)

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

class LowerFormat(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: FormatOp, rewriter: PatternRewriter):
        debug_code(op)
        op_typ = op.typ
        load = llvm.LoadOp(op.msg, op_typ)
        input_val = load.results[0]
        rewriter.insert_op_before_matched_op(load)
        if op_typ == IntegerType(1) or op_typ == IntegerType(8):
            cast_op = arith.ExtSIOp(input_val, IntegerType(32))
            rewriter.insert_op_before_matched_op(cast_op)
            input_val = cast_op.results[0]
            op_typ = IntegerType(32)

        format_str = AddrOfOp.from_string(format_strings[op_typ])
        size = llvm.ConstantOp(IntegerAttr.from_int_and_width(32, 32), IntegerType(32))
        buf = llvm.LoadOp(op.buf, llvm.LLVMPointerType.opaque())
        operands = [buf.results[0], size.results[0], format_str.result, input_val]
        snprintf_call = SnprintFOp.create(operands=operands, result_types=[IntegerType(32)])
        wrap = WrapOp.make(snprintf_call.results[0])
        
        rewriter.insert_op_before_matched_op(format_str)
        rewriter.insert_op_before_matched_op(size)
        rewriter.insert_op_before_matched_op(buf)
        rewriter.insert_op_before_matched_op(snprintf_call)
        rewriter.replace_matched_op(wrap)
        debug_code(op)

class LowerSnprintf(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: SnprintFOp, rewriter: PatternRewriter):
        operands = [op.buf, op.size, op.fmt_ptr, *op.args]
        variadic_args = max(0, len(operands) - 3)
        call = llvm.CallOp("snprintf", *operands, return_type=IntegerType(32), variadic_args=variadic_args)
        operand_segment_sizes = DenseArrayBase.from_list(IntegerType(32), [len(operands), 0])
        call.properties["operandSegmentSizes"] = operand_segment_sizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        call_type = llvm.LLVMFunctionType(
            [llvm.LLVMPointerType.opaque(), IntegerType(32), llvm.LLVMPointerType.opaque()],
            output=llvm.IntegerType(32),
            is_variadic=True
        )
        call.properties["callee_type"] = call_type
        call.properties["var_callee_type"] = call_type
        call.attributes["tbaa"] = BUFFER_PAYLOAD_TBAA
        rewriter.replace_matched_op(call)

class LowerMain(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: MainOp, rewriter: PatternRewriter):
        debug_code(op)
        ret_val = llvm.ConstantOp(llvm.IntegerAttr.from_int_and_width(0,32), llvm.IntegerType(32))
        ret_op = func.Return(ret_val.results[0])
        last_block = op.body.last_block
        first_block = op.body.first_block
        if not last_block or not first_block: raise Exception("no blocks!")
        last_block.add_ops([ret_val, ret_op])
        argc = first_block.insert_arg(IntegerType(32), 0)
        argv = first_block.insert_arg(llvm.LLVMPointerType.opaque(), 1)
        setup = SetupExceptionOp.create(operands=[argc, argv])
        rewriter.insert_op_before(setup, first_block.first_op)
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

class LowerBreak(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: BreakOp, rewriter: PatternRewriter):
        parent_block = op.parent_block()
        parent_region = op.parent_region()
        if not parent_block or not parent_region: raise Exception(f"op should have parents")
        condition_block = op.to
        if not isinstance(condition_block.last_op, cf.ConditionalBranch): raise Exception("not a conditional branch")
        exit_block = condition_block.last_op.successors[-1]
        br = cf.Branch(exit_block)
        if op != parent_block.last_op:
            dead_block = parent_block.split_before(op.next_op)
            rewriter.replace_op(dead_block.last_op, cf.Branch(dead_block))
        rewriter.replace_matched_op(br)

class LowerContinue(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ContinueOp, rewriter: PatternRewriter):
        parent_block = op.parent_block()
        parent_region = op.parent_region()
        if not parent_block or not parent_region: raise Exception(f"op should have parents")
        condition_block = op.to
        if not isinstance(condition_block.last_op, cf.ConditionalBranch): raise Exception("not a conditional branch")
        br = cf.Branch(condition_block)
        next_op = op.next_op
        if op != parent_block.last_op:
            dead_block = parent_block.split_before(op.next_op)
            rewriter.replace_op(dead_block.last_op, cf.Branch(dead_block))
        rewriter.replace_matched_op(br)

class LowerFuncDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: FunctionDefOp, rewriter: PatternRewriter):
        debug_code(op)
        void_return = op.result_type == llvm.LLVMVoidType()
        body = op.body
        last_block = body.last_block
        if not last_block: raise Exception("no last block")
        exit_block = Block([])
        terminator = cf.Branch(exit_block)
        last_block.add_op(terminator)
        if not void_return: exit_arg = exit_block.insert_arg(op.result_type, 0)

        # Convert return ops into branches to exit block
        ret_ops = chain.from_iterable([[op for op in block.ops if isinstance(op, ReturnOp)] for block in body.blocks])
        for ret_op in ret_ops:
            parent_block = ret_op.parent_block()
            parent_region = ret_op.parent_region()
            if not parent_block or not parent_region or parent_region != body: continue
            if void_return:
                br = cf.Branch(exit_block)
            else:
                unwrap = UnwrapOp.create(operands=[ret_op.value], result_types=[op.result_type])
                rewriter.insert_op_before(unwrap, ret_op)
                br = cf.Branch(exit_block, unwrap.results[0])
            rewriter.insert_op_before(br, ret_op)
            dead_block = parent_block.split_before(ret_op)
            rewriter.replace_op(dead_block.last_op, cf.Branch(dead_block))

        # Add a return op to the exit block
        new_ret = func.Return(exit_arg) if not void_return else func.Return()
        exit_block.add_op(new_ret)
        body.add_block(exit_block)
        result_types = [] if void_return else [op.result_type]
        body = op.detach_region(body)

        # Any branch to exit block with the wrong number of arguments is converted into infinite loop
        for block in body.blocks:
            if not isinstance(block.last_op, cf.Branch): continue
            if not void_return and exit_block in block.last_op.successors and len([*block.last_op.arguments]) == 0:
                rewriter.replace_op(block.last_op, cf.Branch(block))

        func_op = func.FuncOp(name=op.func_name.data, function_type=([arg.type for arg in body.first_block.args], result_types), region=body)
        rewriter.replace_matched_op(func_op)
        debug_code(op)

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
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: MethodCallLike, rewriter: PatternRewriter):

        result_type = None if op.ret_type_unq == llvm.LLVMVoidType() else op.ret_type_unq
        
        dense_ary_0 = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        dense_ary_1 = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [3])
        vptr = op.vptr()
        invariant1 = InvariantOp.make(vptr.results[0], op.vtable_size.value.data * 8)
        vtbl_type = llvm.LLVMArrayType.from_size_and_type(op.vtable_size.value, llvm.LLVMPointerType.opaque())
        adjustment = op.adjustment(vtable_buffer_size())
        offsetted = llvm.GEPOp.from_mixed_indices(vptr.results[0], [adjustment.results[0]], pointee_type=llvm.LLVMPointerType.opaque())

        fptr_ptr = llvm.GEPOp.from_mixed_indices(offsetted.results[0], [op.offset.value.data], pointee_type=llvm.LLVMPointerType.opaque())
        fptr = llvm.LoadOp(fptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        concrete_ary = llvm.LLVMStructType.from_type_list([llvm.LLVMPointerType.opaque() for t in op.vptrs.data])
        concrete_types = AllocateOp.make(concrete_ary)
        ops = [vptr, invariant1, adjustment, offsetted, fptr_ptr, fptr, concrete_types]

        ary_0 = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        for (i, element) in enumerate(op.vptrs.data):
            is_fat_ptr = op.args[i].type == FatPtr.basic("").base_typ() and element == NoneAttr()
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

        behavior_call = llvm.CallOp(op.wrapper_name(), fptr.results[0], *op.behavior_args(concrete_types.results[0]), return_type=llvm.LLVMPointerType.opaque())

        call_indirect = llvm.CallIndirectOp(behavior_call.results[0], *op.method_args(), return_type=result_type)
        #call_indirect.properties["no_unwind"] = UnitAttr()

        if(op.ret_type == llvm.LLVMVoidType()):
            rewriter.inline_block_before_matched_op(Block([*ops, behavior_call]))
            rewriter.replace_matched_op(call_indirect)
            return

        wrap = WrapOp.make(call_indirect.results[0])
        rewriter.inline_block_before_matched_op(Block([*ops, behavior_call, call_indirect]))
        rewriter.replace_matched_op(wrap)

class LowerAccessorDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: AccessorDefOp, rewriter: PatternRewriter):
        body_block = Block([])
        body = Region([body_block])
        pair_type = llvm.LLVMStructType.from_type_list([llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque()])
        pair = llvm.UndefOp(pair_type)
        getter = AddrOfOp.from_stringattr(op.getter_name)
        setter = AddrOfOp.from_stringattr(op.setter_name)
        dense_ary0 = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        insert1 = llvm.InsertValueOp(dense_ary0, pair.results[0], getter.results[0])
        dense_ary1 = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
        insert2 = llvm.InsertValueOp(dense_ary1, insert1.results[0], setter.results[0])
        ret = llvm.ReturnOp.create(operands=[insert2.results[0]])
        body.block.add_ops([getter, setter, pair, insert1, insert2, ret])

        glob = GlobalOp(
                sym_name=op.meth_name,
                global_type=pair_type,
                linkage=llvm.LinkageAttr("internal"),
                constant=True
        )
        glob.regions = (body,)
        body.parent = glob
        rewriter.replace_matched_op(glob)

class LowerDataSizeDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: DataSizeDefOp, rewriter: PatternRewriter):
        return_type = llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])
        ftype = llvm.LLVMFunctionType([llvm.LLVMPointerType.opaque()], return_type)
        body_block = Block([])
        parameterization = body_block.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        body = Region([body_block])

        current_offset = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 64), IntegerType(64))
        max_align = llvm.ConstantOp(IntegerAttr.from_int_and_width(1, 64), IntegerType(64))
        false = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1))
        zero = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 64), IntegerType(64))
        one = llvm.ConstantOp(IntegerAttr.from_int_and_width(1, 64), IntegerType(64))
        sixty_three = llvm.ConstantOp(IntegerAttr.from_int_and_width(63, 64), IntegerType(64))
        body_block.add_ops([current_offset, max_align, false, zero, one, sixty_three])

        for i, t in enumerate(op.types.data):
            if isinstance(t, IntegerAttr):
                # not statically known size
                gep = llvm.GEPOp(parameterization, [t.value.data + 1], pointee_type=llvm.LLVMPointerType.opaque())
                load0 = llvm.LoadOp(gep.results[0], llvm.LLVMPointerType.opaque())
                call = SizeOp.make(load0.results[0])

                dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
                size = llvm.ExtractValueOp(dense_ary, call.results[0], IntegerType(64))
                dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
                alignment = llvm.ExtractValueOp(dense_ary, call.results[0], IntegerType(64))
                body_block.add_ops([gep, load0, call, size, alignment])
            else:
                # a statically known field
                size = TypeSizeOp.create(attributes={"typ":t}, result_types=[IntegerType(64)])
                alignment = TypeAlignmentOp.create(attributes={"typ":t}, result_types=[IntegerType(64)])
                body_block.add_ops([size, alignment])
            cmp_align = arith.Cmpi(alignment.results[0], max_align.results[0], "ugt")
            max_align = arith.Select(cmp_align.results[0], alignment.results[0], max_align.results[0])
            rem = arith.RemUI(current_offset.results[0], alignment.results[0])
            cmp_rem = mid.ComparisonOp.make(zero.results[0], rem.results[0], "EQ")
            high_end_pad = mid.ArithmeticOp.make("SUB", alignment.results[0], rem.results[0])
            padding = arith.Select(cmp_rem.results[0], zero.results[0], high_end_pad.results[0])
            padded_size = mid.ArithmeticOp.make("ADD", size.results[0], padding.results[0])
            current_offset = mid.ArithmeticOp.make("ADD", current_offset.results[0], padded_size.results[0])
            body_block.add_ops([
                cmp_align, max_align,
                rem, cmp_rem, high_end_pad, padding, padded_size, current_offset
            ])

        rem_final = arith.RemUI(current_offset.results[0], max_align.results[0])
        cmp_rem_final = mid.ComparisonOp.make(rem_final.results[0], zero.results[0], "EQ")
        high_pad_final = mid.ArithmeticOp.make("SUB", max_align.results[0], rem_final.results[0])
        padding_final = arith.Select(cmp_rem_final.results[0], zero.results[0], high_pad_final.results[0])
        final_size = mid.ArithmeticOp.make("ADD", current_offset.results[0], padding_final.results[0])

        undef = llvm.UndefOp(return_type)
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        insert1 = llvm.InsertValueOp(dense_ary, undef.results[0], final_size.results[0])
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
        insert2 = llvm.InsertValueOp(dense_ary, insert1.results[0], max_align.results[0])

        ret = llvm.ReturnOp.create(operands=[insert2.results[0]])
        body_block.add_ops([rem_final, cmp_rem_final, high_pad_final, padding_final, final_size, undef, insert1, insert2, ret])

        func_op = llvm.FuncOp(op.meth_name.data, ftype, body=body, linkage=llvm.LinkageAttr("external"))
        rewriter.replace_matched_op(func_op)

class LowerGetterDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GetterDefOp, rewriter: PatternRewriter):
        body_block = Block([])
        data_ptr = body_block.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        body = Region([body_block])

        field_ops, field_gep = layout_field_address(data_ptr, op.types.data, op.offset.value.data)
        body_block.add_ops(field_ops)
        if op.box:
            if op.parameterization:
                parameterization = AddrOfOp.from_stringattr(op.parameterization)
                specialized = llvm.LoadOp(parameterization.results[0], llvm.LLVMPointerType.opaque())
                box_fn_ptr = llvm.GEPOp(specialized.results[0], [7], pointee_type=llvm.LLVMPointerType.opaque())
                box_fn = llvm.LoadOp(box_fn_ptr.results[0], llvm.LLVMPointerType.opaque())
                box_type = TypeParameter.make("", "").base_typ()
                body_block.add_ops([parameterization, specialized, box_fn_ptr, box_fn])

                return_val = llvm.CallOp("box_wrapper", box_fn.results[0], field_gep.results[0], parameterization.results[0], return_type=box_type)
                operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [3, 0])
                return_val.properties["operandSegmentSizes"] = operandSegmentSizes
                return_val.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])

            if not op.parameterization and isinstance(op.types.data[op.offset.value.data], IntegerAttr):
                parameterization_ptr = llvm.GEPOp(data_ptr, [op.types.data[op.offset.value.data].value.data], pointee_type=llvm.LLVMPointerType.opaque())
                parameterization = llvm.LoadOp(parameterization_ptr.results[0], llvm.LLVMPointerType.opaque())
                specialized = llvm.LoadOp(parameterization.results[0], llvm.LLVMPointerType.opaque())
                box_fn_ptr = llvm.GEPOp(specialized.results[0], [7], pointee_type=llvm.LLVMPointerType.opaque())
                box_fn = llvm.LoadOp(box_fn_ptr.results[0], llvm.LLVMPointerType.opaque())
                box_type = TypeParameter.make("", "").base_typ()
                body_block.add_ops([parameterization_ptr, parameterization, specialized, box_fn_ptr, box_fn])

                return_val = llvm.CallOp("box_wrapper", box_fn.results[0], field_gep.results[0], parameterization.results[0], return_type=box_type)
                operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [3, 0])
                return_val.properties["operandSegmentSizes"] = operandSegmentSizes
                return_val.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
            if not op.parameterization and not isinstance(op.types.data[op.offset.value.data], IntegerAttr):
                specialized = AddrOfOp.from_stringattr(op.specialized_name)
                box_fn_ptr = llvm.GEPOp(specialized.results[0], [7], pointee_type=llvm.LLVMPointerType.opaque())
                box_fn = llvm.LoadOp(box_fn_ptr.results[0], llvm.LLVMPointerType.opaque())
                box_type = TypeParameter.make("", "").base_typ()
                body_block.add_ops([specialized, box_fn_ptr, box_fn])
                return_val = llvm.CallOp("box_wrapper", box_fn.results[0], field_gep.results[0], field_gep.results[0], return_type=box_type)
                operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [3, 0])
                return_val.properties["operandSegmentSizes"] = operandSegmentSizes
                return_val.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        else:
            return_val = UnwrapOp.create(operands=[field_gep.results[0]], result_types=[op.original_type])

        ret = llvm.ReturnOp.create(operands=[return_val.results[0]])
        body_block.add_ops([return_val, ret])

        func_op = func.FuncOp(op.meth_name.data, ([llvm.LLVMPointerType.opaque()], [op.original_type]), region=body)
        rewriter.replace_matched_op(func_op)

class LowerSetterDef(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: SetterDefOp, rewriter: PatternRewriter):
        body_block = Block([])
        data_ptr = body_block.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        value = body_block.insert_arg(op.original_type, 1)
        body = Region([body_block])

        field_ops, field_gep = layout_field_address(data_ptr, op.types.data, op.offset.value.data)
        body_block.add_ops(field_ops)
        if op.unbox:
            if op.parameterization:
                parameterization = AddrOfOp.from_stringattr(op.parameterization)
                specialized = llvm.LoadOp(parameterization.results[0], llvm.LLVMPointerType.opaque())
                unbox_fn_ptr = llvm.GEPOp(specialized.results[0], [8], pointee_type=llvm.LLVMPointerType.opaque())
                unbox_fn = llvm.LoadOp(unbox_fn_ptr.results[0], llvm.LLVMPointerType.opaque())
                body_block.add_ops([parameterization, specialized, unbox_fn_ptr, unbox_fn])

                do_set = llvm.CallOp("unbox_wrapper", unbox_fn.results[0], value, parameterization.results[0], field_gep.results[0])
                operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [4, 0])
                do_set.properties["operandSegmentSizes"] = operandSegmentSizes
                do_set.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
            if not op.parameterization and isinstance(op.types.data[op.offset.value.data], IntegerAttr):
                parameterization_ptr = llvm.GEPOp(data_ptr, [op.types.data[op.offset.value.data].value.data], pointee_type=llvm.LLVMPointerType.opaque())
                parameterization = llvm.LoadOp(parameterization_ptr.results[0], llvm.LLVMPointerType.opaque())
                specialized = llvm.LoadOp(parameterization.results[0], llvm.LLVMPointerType.opaque())
                unbox_fn_ptr = llvm.GEPOp(specialized.results[0], [8], pointee_type=llvm.LLVMPointerType.opaque())
                unbox_fn = llvm.LoadOp(unbox_fn_ptr.results[0], llvm.LLVMPointerType.opaque())
                body_block.add_ops([parameterization_ptr, parameterization, specialized, unbox_fn_ptr, unbox_fn])
                do_set = llvm.CallOp("unbox_wrapper", unbox_fn.results[0], value, parameterization.results[0], field_gep.results[0])
                operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [4, 0])
                do_set.properties["operandSegmentSizes"] = operandSegmentSizes
                do_set.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
            if not op.parameterization and not isinstance(op.types.data[op.offset.value.data], IntegerAttr):
                specialized = AddrOfOp.from_stringattr(op.specialized_name)
                unbox_fn_ptr = llvm.GEPOp(specialized.results[0], [8], pointee_type=llvm.LLVMPointerType.opaque())
                unbox_fn = llvm.LoadOp(unbox_fn_ptr.results[0], llvm.LLVMPointerType.opaque())
                body_block.add_ops([specialized, unbox_fn_ptr, unbox_fn])
                do_set = llvm.CallOp("unbox_wrapper", unbox_fn.results[0], value, field_gep.results[0], field_gep.results[0])
                operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [4, 0])
                do_set.properties["operandSegmentSizes"] = operandSegmentSizes
                do_set.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        else:
            wrapped_value = WrapOp.make(value)
            do_set = MemCpyOp.make(wrapped_value.results[0], field_gep.results[0], op.original_type)
            body_block.add_op(wrapped_value)

        ret = llvm.ReturnOp.create()
        body_block.add_ops([do_set, ret])

        func_op = func.FuncOp(op.meth_name.data, ([llvm.LLVMPointerType.opaque(), op.original_type], []), region=body)
        rewriter.replace_matched_op(func_op)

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

        entry.add_ops([alloca, gep, vptr, store, data_size_fn, call, data_size, false, threshold, small_struct, br])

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
            return_ptr = ParameterizationOp.make([], op.id_hierarchy, op.name_hierarchy)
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

class LowerArgPasser(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: ArgPasserOp, rewriter: PatternRewriter):
        body = Block([])
        current_coroutine = body.insert_arg(llvm.LLVMPointerType.opaque(), 0)

        buf_type = llvm.LLVMArrayType.from_size_and_type(3, llvm.LLVMPointerType.opaque())
        base_param_types = [*op.arg_types]
        args_types = llvm.LLVMStructType.from_type_list([op.yield_type, *base_param_types])
        base_ret_types = [op.ret_type] if op.ret_type else []
        ret_flags = [llvm.LLVMStructType.from_type_list([llvm.LLVMPointerType.opaque(), op.ret_type])] if op.ret_flag else base_ret_types
        args_struct = llvm.LLVMStructType.from_type_list([
            llvm.LLVMPointerType.opaque(), buf_type, llvm.LLVMPointerType.opaque(), IntegerType(1), args_types
        ])
        ret_struct = llvm.LLVMStructType.from_type_list([
            llvm.LLVMPointerType.opaque(), buf_type, llvm.LLVMPointerType.opaque(), IntegerType(1), *ret_flags
        ])
        geps = [llvm.GEPOp(current_coroutine, [0, 4, i + 1], pointee_type=args_struct) for (i, param_type) in enumerate(base_param_types)]
        loads = [llvm.LoadOp(geps[i].results[0], param_type) for (i, param_type) in enumerate(base_param_types)]
        ftype = FunctionType.from_lists(base_param_types, base_ret_types)
        func_ptr = llvm.LoadOp(current_coroutine, llvm.LLVMPointerType.opaque())
        laundered = builtin.UnrealizedConversionCastOp.create(operands=[func_ptr.results[0]], result_types=[ftype])
        call_indirect = func.CallIndirect(laundered.results[0], [load.results[0] for load in loads], base_ret_types)
        body.add_ops([*geps, *loads, func_ptr, laundered, call_indirect])
        if op.ret_type:
            if op.ret_flag:
                result_gep = llvm.GEPOp(current_coroutine, [0, 4, 1], pointee_type=ret_struct)
                store = llvm.StoreOp(call_indirect.results[0], result_gep.results[0])
                body.add_ops([result_gep, store])
                flag_gep = llvm.GEPOp(current_coroutine, [0, 4, 0], pointee_type=ret_struct)
                flag = AddrOfOp.from_stringattr(op.ret_flag)
                store = llvm.StoreOp(flag.results[0], flag_gep.results[0])
                body.add_ops([flag_gep, flag, store])
            else:
                result_gep = llvm.GEPOp(current_coroutine, [0, 4, 0], pointee_type=ret_struct)
                store = llvm.StoreOp(call_indirect.results[0], result_gep.results[0])
                body.add_ops([result_gep, store])
        ret = func.Return()
        body.add_op(ret)
        
        op = func.FuncOp(op.func_name.data, ([llvm.LLVMPointerType.opaque()],[]), region=Region([body]))
        rewriter.replace_matched_op(op)

class LowerBufferFiller(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: BufferFillerOp, rewriter: PatternRewriter):
        body = Block([])
        args = [body.insert_arg(t, i) for i, t in enumerate(op.arg_types)]
        current_coroutine = body.insert_arg(llvm.LLVMPointerType.opaque(), 0)

        buf_type = llvm.LLVMArrayType.from_size_and_type(3, llvm.LLVMPointerType.opaque())
        base_param_types = [*op.arg_types]
        args_types = llvm.LLVMStructType.from_type_list([op.yield_type, *base_param_types])
        args_struct = llvm.LLVMStructType.from_type_list([
            llvm.LLVMPointerType.opaque(), buf_type, llvm.LLVMPointerType.opaque(), IntegerType(1), args_types
        ])
        geps = [llvm.GEPOp(current_coroutine, [0, 4, i + 1], pointee_type=args_struct) for (i, param_type) in enumerate(base_param_types)]
        stores = [llvm.StoreOp(arg, geps[i].results[0]) for (i, arg) in enumerate(args)]
        ret = func.Return()
        body.add_ops([*geps, *stores, ret])
        
        op = func.FuncOp(op.func_name.data, ([llvm.LLVMPointerType.opaque(), *op.arg_types],[]), region=Region([body]))
        rewriter.replace_matched_op(op)

class LowerFieldAccess(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: FieldAccessOp, rewriter: PatternRewriter):

        fat_base = FatPtr.basic("").base_typ()

        vptr = llvm.LoadOp(op.fat_ptr, llvm.LLVMPointerType.opaque())
        invariant2 = InvariantOp.make(vptr.results[0], op.vtable_bytes.value.data)

        adjustment_ptr = llvm.GEPOp(op.fat_ptr, [0, 3], pointee_type=fat_base)
        adjustment = llvm.LoadOp(adjustment_ptr.results[0], IntegerType(32))

        offsetted = llvm.GEPOp.from_mixed_indices(vptr.results[0], [adjustment.results[0]], pointee_type=llvm.LLVMPointerType.opaque())
        fptr_ptr = llvm.GEPOp.from_mixed_indices(offsetted.results[0], [op.offset.value.data], pointee_type=llvm.LLVMPointerType.opaque())
        fptr = llvm.LoadOp(fptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        
        rewriter.inline_block_before_matched_op(Block([vptr, invariant2, adjustment_ptr, adjustment, offsetted, fptr_ptr]))
        rewriter.replace_matched_op(fptr)

class LowerGetField(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GetFieldOp, rewriter: PatternRewriter):
        fat_base = FatPtr.basic("").base_typ()
        data_ptr_ptr = llvm.GEPOp(op.fat_ptr, [0, 1], pointee_type=fat_base)
        data_ptr = llvm.LoadOp(data_ptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        attr_dict = {"vtable_bytes":op.vtable_bytes, "offset":op.offset}
        pair_addr = FieldAccessOp.create(operands=[op.fat_ptr], attributes=attr_dict, result_types=[llvm.LLVMPointerType.opaque()])
        
        pair_type = llvm.LLVMStructType.from_type_list([llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque()])
        
        getter_ptr = llvm.GEPOp(pair_addr.results[0], [0, 0], pointee_type=pair_type)
        getter = llvm.LoadOp(getter_ptr.results[0], llvm.LLVMPointerType.opaque())
        #dict_ary = ArrayAttr([DictionaryAttr({"llvm.readonly":UnitAttr()})])
        field = llvm.CallIndirectOp(getter.results[0], data_ptr.results[0], return_type=op.original_type)
        field.properties["no_unwind"] = UnitAttr()
        field.properties["will_return"] = UnitAttr()
        field.properties["memory_effects"] = llvm.MemEffectsAttr("other = none, argMem = read, inaccessibleMem = readwrite")
        wrap = WrapOp.make(field.results[0])
        rewriter.inline_block_before_matched_op(Block([data_ptr_ptr, data_ptr, pair_addr, getter_ptr, getter, field]))
        if op.assumed_type:
            assumed_type = AddrOfOp.from_stringattr(op.assumed_type)
            assume = llvm.CallOp("assume_offset", wrap.results[0], assumed_type.results[0])
            operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
            assume.properties["operandSegmentSizes"] = operandSegmentSizes
            assume.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
            rewriter.inline_block_after_matched_op(Block([assumed_type, assume]))
        
        rewriter.replace_matched_op(wrap)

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
        call.properties["memory_effects"] = llvm.MemEffectsAttr("other = none, argMem = read, inaccessibleMem = readwrite")
        rewriter.inline_block_before_matched_op(Block([getter, unwrapped]))
        rewriter.replace_matched_op(call)

class LowerGetHiddenRegion(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GetHiddenRegionOp, rewriter: PatternRewriter):
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [1])
        data_ptr = llvm.ExtractValueOp(dense_ary, op.fat_ptr, llvm.LLVMPointerType.opaque())
        field_ops, field_gep = layout_field_address(data_ptr.results[0], op.types.data, op.offset.value.data)
        region = llvm.LoadOp(field_gep.results[0], llvm.LLVMPointerType.opaque())
        rewriter.inline_block_before_matched_op(Block([data_ptr, *field_ops]))
        rewriter.replace_matched_op(region)

class LowerGetTypeField(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: GetTypeFieldOp, rewriter: PatternRewriter):
        fat_base = FatPtr.basic("").base_typ()
        data_ptr_ptr = llvm.GEPOp(op.fat_ptr, [0, 1], pointee_type=fat_base)
        data_ptr = llvm.LoadOp(data_ptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        attr_dict = {"vtable_bytes":op.vtable_bytes, "offset":op.offset}
        accessor = FieldAccessOp.create(operands=[op.fat_ptr], attributes=attr_dict, result_types=[llvm.LLVMPointerType.opaque()])

        call = llvm.CallOp("typegetter_wrapper", accessor.results[0], data_ptr.results[0], return_type=llvm.LLVMPointerType.opaque())
        operandSegmentSizes = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        call.properties["operandSegmentSizes"] = operandSegmentSizes
        call.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
    
        rewriter.inline_block_before_matched_op(Block([data_ptr_ptr, data_ptr, accessor]))
        rewriter.replace_matched_op(call)

class LowerSetField(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: SetFieldOp, rewriter: PatternRewriter):
        fat_base = FatPtr.basic("").base_typ()
        data_ptr_ptr = llvm.GEPOp(op.fat_ptr, [0, 1], pointee_type=fat_base)
        data_ptr = llvm.LoadOp(data_ptr_ptr.results[0], llvm.LLVMPointerType.opaque())
        attr_dict = {"vtable_bytes":op.vtable_bytes, "offset":op.offset}
        pair_addr = FieldAccessOp.create(operands=[op.fat_ptr], attributes=attr_dict, result_types=[llvm.LLVMPointerType.opaque()])
        
        pair_type = llvm.LLVMStructType.from_type_list([llvm.LLVMPointerType.opaque(), llvm.LLVMPointerType.opaque()])
        
        setter_ptr = llvm.GEPOp(pair_addr.results[0], [0, 1], pointee_type=pair_type)
        setter = llvm.LoadOp(setter_ptr.results[0], llvm.LLVMPointerType.opaque())
        unwrap = UnwrapOp.create(operands=[op.value], result_types=[op.original_type])
        #dict_ary = ArrayAttr([DictionaryAttr({"llvm.writeonly":UnitAttr()}), DictionaryAttr({})])
        set_field = llvm.CallIndirectOp(setter.results[0], data_ptr.results[0], unwrap.results[0])
        set_field.properties["no_unwind"] = UnitAttr()
        set_field.properties["will_return"] = UnitAttr()
        set_field.properties["memory_effects"] = llvm.MemEffectsAttr("other = none, argMem = readwrite, inaccessibleMem = none")
        rewriter.inline_block_before_matched_op(Block([data_ptr_ptr, data_ptr, pair_addr, setter_ptr, setter, unwrap]))
        rewriter.replace_matched_op(set_field)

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
