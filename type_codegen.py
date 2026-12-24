from hi import Buffer, Coro, FatPtr, Function, Intersection, Tuple, TypeParameter, Union
from mid import AddrOfOp, AllocateOp, TypeCompareDefOp, TypeMatchOp
from xdsl.dialects import arith, cf, func, llvm
from xdsl.dialects.builtin import ArrayAttr, DenseArrayBase, IntegerAttr, IntegerType, StringAttr
from xdsl.ir import Block, Region
from xdsl.pattern_rewriter import PatternRewriter, RewritePattern, op_type_rewrite_pattern


PTR = llvm.LLVMPointerType.opaque()
BIT = IntegerType(1)
INT = IntegerType(32)


def arguments(typ):
    if isinstance(typ, (Tuple, Union, Intersection)): return list(typ.types.data)
    if isinstance(typ, Buffer): return [typ.elem_type]
    if isinstance(typ, Function): return list(typ.signature_types)
    if isinstance(typ, Coro): return [typ.input_type]
    return list(typ.type_params.data) if isinstance(typ, FatPtr) and isinstance(typ.type_params, ArrayAttr) else []


def type_comparison(owner):
    source = owner.type_env.simplify(owner.type())
    views = []
    for typ in (source, *owner.type_env.ancestors(source)):
        if typ in [view.data[0] for view in views]: continue
        variances = owner.type_env.get_class(None, typ).definition.variances if isinstance(typ, FatPtr) else []
        paths = owner.conditions().get(typ.symbol(), ())
        clauses = ArrayAttr(ArrayAttr(ArrayAttr([b.parameter, b.upper]) for b in path) for path in paths)
        views.append(ArrayAttr([typ, DenseArrayBase.from_list(IntegerType(32), variances), clauses]))
    storage = [owner.field_storage_offset(owner.type_field_of(typ)) for typ in owner.type_parameters]
    attrs = dict(sym_name=StringAttr("_type_match_" + owner.symbol_name()), views=ArrayAttr(views))
    attrs["storage"] = DenseArrayBase.from_list(IntegerType(32), storage)
    return TypeCompareDefOp.create(attributes=attrs)


class Comparison:
    def __init__(self, op):
        self.op = op
        self.type = op.views.data[0].data[0]
        self.entry = Block(arg_types=[PTR, PTR, BIT, BIT])
        self.region = Region([self.entry])
        self.block = self.entry
        self.source, self.target, self.exact, self.value = self.entry.args
        self.parameters = list(arguments(self.type))

    def emit(self, op):
        self.block.add_op(op)
        return op.results[0] if op.results else None

    def bit(self, value):
        return self.emit(llvm.ConstantOp(IntegerAttr(int(value), BIT), BIT))

    def integer(self, value):
        return self.emit(llvm.ConstantOp(IntegerAttr(value, INT), INT))

    def slot(self, base, index):
        return self.emit(llvm.GEPOp(base, [index], pointee_type=PTR))

    def load(self, base, index):
        return self.emit(llvm.LoadOp(self.slot(base, index), PTR))

    def parameter(self, typ):
        if typ not in self.parameters: raise ValueError(f"{self.op.sym_name}: unknown parameter {typ}")
        index = self.parameters.index(typ)
        data = self.load(self.source, 1)
        stored = self.slot(data, self.op.storage.as_tuple()[index])
        declared = self.slot(self.source, index + 1)
        address = self.emit(arith.Select(self.value, stored, declared))
        return self.emit(llvm.LoadOp(address, PTR))

    def descriptor(self, typ):
        if isinstance(typ, TypeParameter): return self.parameter(typ)
        children = arguments(typ)
        values = [self.emit(AddrOfOp.from_stringattr(typ.symbol()))]
        values.extend(self.descriptor(child) for child in children)
        values.append(self.emit(llvm.ZeroOp.create(result_types=[PTR])))
        storage = self.emit(AllocateOp.make(llvm.LLVMArrayType.from_size_and_type(len(values), PTR)))
        for index, value in enumerate(values): self.emit(llvm.StoreOp(value, self.slot(storage, index)))
        return storage

    def conditions(self, paths):
        if not paths.data: return self.bit(True)
        accepted = self.bit(False)
        for path in paths:
            accepted = self.emit(arith.OrI(accepted, self.path_matches(path)))
        return accepted

    def path_matches(self, path):
        matches = self.bit(True)
        for bound in path:
            left, right = map(self.descriptor, bound)
            operands = [left, right, self.bit(False)]
            holds = self.emit(TypeMatchOp.create(operands=operands, result_types=[BIT]))
            matches = self.emit(arith.AndI(matches, holds))
        return matches

    def match_view(self, typ, variances, paths, rank):
        result = self.conditions(paths)
        children = arguments(typ)
        # Overload dispatch uses empty argument lists for nominal-only patterns.
        if children and variances:
            child = self.load(self.target, 1)
            address = self.emit(llvm.PtrToIntOp(child, IntegerType(64)))
            empty = self.emit(llvm.ConstantOp(IntegerAttr(0, IntegerType(64)), IntegerType(64)))
            unconstrained = self.emit(arith.Cmpi(address, empty, "eq"))
            accept, compare = Block(), Block()
            self.region.add_block([accept, compare])
            self.emit(cf.ConditionalBranch(unconstrained, accept, [], compare, []))
            self.block = accept
            self.emit(func.Return(self.emit(arith.Select(result, self.integer(rank), self.integer(-1)))))
            self.block = compare
        for index, (child, variance) in enumerate(zip(children, variances)):
            source, target = self.descriptor(child), self.load(self.target, index + 1)
            if variance < 0: source, target = target, source
            exact = self.bit(True) if variance == 0 else self.exact
            equal = self.emit(TypeMatchOp.create(operands=[source, target, exact], result_types=[BIT]))
            result = self.emit(arith.AndI(result, equal))
        result = self.emit(arith.Select(result, self.integer(rank), self.integer(-1)))
        self.emit(func.Return(result))

    def accepts(self, typ, target_type):
        expected = self.emit(AddrOfOp.from_stringattr(typ.symbol()))
        left = self.emit(llvm.PtrToIntOp(target_type, IntegerType(64)))
        right = self.emit(llvm.PtrToIntOp(expected, IntegerType(64)))
        matches = self.emit(arith.Cmpi(left, right, "eq"))
        if typ == self.type: return matches
        inexact = self.emit(arith.XOrI(self.exact, self.bit(True)))
        return self.emit(arith.AndI(matches, inexact))

    def build(self):
        target_type = self.load(self.target, 0)
        for rank, view in enumerate(self.op.views):
            typ, variances, paths = view.data
            matches = self.accepts(typ, target_type)
            success, failure = Block(), Block()
            self.region.add_block([success, failure])
            self.emit(cf.ConditionalBranch(matches, success, [], failure, []))
            self.block = success
            self.match_view(typ, variances.as_tuple(), paths, rank)
            self.block = failure
        self.emit(func.Return(self.integer(-1)))
        result = func.FuncOp(self.op.sym_name.data, ([PTR, PTR, BIT, BIT], [INT]), self.region)
        return result


class LowerTypeComparison(RewritePattern):
    @op_type_rewrite_pattern
    def match_and_rewrite(self, op: TypeCompareDefOp, rewriter: PatternRewriter):
        rewriter.replace_matched_op(Comparison(op).build())
