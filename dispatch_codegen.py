from dataclasses import dataclass

from hi import Any, FatPtr, TypeParameter, Union
from mid import (
    AddrOfOp, AllocateOp, ContextPartOp, ExternalTypeDefOp, SetOffsetOp, TypeMatchOp, TypeRankOp, WrapOp,
)
from scope import Scope
from type_codegen import BIT, INT, PTR, arguments
from utils import get_nested_type_parameters, vtable_buffer_size
from xdsl.dialects import arith, builtin, func, llvm
from xdsl.dialects.builtin import ArrayAttr, IntegerAttr, StringAttr


@dataclass
class Candidate:
    types: list
    descriptors: list
    ranks: list
    matched: object
    function: object


class Dispatch:
    def __init__(self, behavior, scope, view, name):
        self.behavior, self.parent, self.view, self.name = behavior, scope, view, name
        self.scope = Scope(scope, behavior=behavior)
        self.block = self.scope.region.block
        self.table = self.block.insert_arg(PTR, 0)
        self.receiver = behavior.fat_ptr(self.block)
        self.direct = self.receiver is not None and behavior.arity == 0
        if self.direct: self.block.insert_arg(self.receiver.type, 1)
        self.context = None
        self.method = None
        self.descriptors = {}

    def emit(self, op):
        self.block.add_op(op)
        return op.results[0] if op.results else None

    def bit(self, value):
        return self.emit(llvm.ConstantOp(IntegerAttr(int(value), BIT), BIT))

    def integer(self, value):
        return self.emit(llvm.ConstantOp(IntegerAttr(value, INT), INT))

    def load(self, base, index):
        slot = self.emit(llvm.GEPOp(base, [index], pointee_type=PTR))
        return self.emit(llvm.LoadOp(slot, PTR))

    def prepare(self):
        self.context = self.table if self.direct else self.load(self.table, self.behavior.arity * 2)
        if self.receiver is None:
            parameters = self.emit(ContextPartOp.make(self.context, 1))
            called = self.emit(ContextPartOp.make(self.context, 3))
            self.scope.symbol_table.update(class_parameterizations=parameters, called_type=called)
            return
        typ = self.behavior.cls.type()
        value = self.emit(WrapOp.make(self.receiver, typ))
        self.emit(SetOffsetOp.create(operands=[value], attributes={"to_typ":typ.symbol()}))
        self.scope.symbol_table["self"] = value
        self.scope.type_table["self"] = typ

    def storage(self, head, children):
        values = [head, *children, self.emit(llvm.ZeroOp.create(result_types=[PTR]))]
        result = self.emit(AllocateOp.make(llvm.LLVMArrayType.from_size_and_type(len(values), PTR)))
        for index, value in enumerate(values):
            slot = self.emit(llvm.GEPOp(result, [index], pointee_type=PTR))
            self.emit(llvm.StoreOp(value, slot))
        return result

    def parameter(self, typ):
        if typ not in self.method.type_params: return self.scope.get_parameterization(typ)
        symbol = "type_wildcard"
        if symbol not in self.parent.comp_unit.codegenned:
            self.parent.region.last_block.add_op(ExternalTypeDefOp.create(attributes={"class_name":StringAttr(symbol)}))
            self.parent.comp_unit.codegenned.add(symbol)
        head = self.emit(AddrOfOp.from_string(symbol))
        return self.storage(head, [self.descriptor(self.method.type_env.bound(typ))])

    def descriptor(self, typ):
        if typ in self.descriptors: return self.descriptors[typ]
        if isinstance(typ, TypeParameter):
            self.descriptors[typ] = self.parameter(typ)
            return self.descriptors[typ]
        if not get_nested_type_parameters(typ):
            result = self.scope.get_parameterization(typ)
            self.descriptors[typ] = result
            return result
        children = arguments(typ)
        if isinstance(typ, FatPtr) and children and all(self.unconstrained(child) for child in children): children = []
        head = self.emit(AddrOfOp.from_stringattr(typ.symbol()))
        result = self.storage(head, [self.descriptor(child) for child in children])
        self.descriptors[typ] = result
        return result

    def unconstrained(self, typ):
        return typ in self.method.type_params and self.method.type_env.bound(typ) == Any()

    def function(self, method):
        adapter = self.view.adapters.get(method) if self.view else None
        if adapter:
            address = self.emit(AddrOfOp.from_symbol(adapter.symbol()))
            if not adapter.can_use_direct_entry(): return address
            symbol = method.definition.qualified_name() + "$result_entry"
            return self.emit(func.Call(symbol, [address], [PTR]))
        vptr = self.emit(self.behavior.vptr(self.receiver))
        index = self.behavior.current_method_offset(method) + vtable_buffer_size()
        return self.load(vptr, index)

    def union_rank(self, typ, position):
        ranks = [self.rank(member, position, self.descriptor(member)) for member in typ.types]
        best = ranks[0]
        for rank in ranks[1:]:
            better = self.emit(arith.Cmpi(rank, best, "ult"))
            best = self.emit(arith.Select(better, rank, best))
        return best

    def rank(self, typ, position, descriptor):
        if isinstance(typ, Union): return self.union_rank(typ, position)
        tag = self.load(self.table, position)
        value = self.load(self.table, self.behavior.arity + position)
        context = self.context
        if self.receiver is None: context = self.emit(ContextPartOp.make(context, 0))
        declared = self.load(context, position)
        return self.emit(TypeRankOp.create(operands=[tag, value, declared, descriptor], result_types=[INT]))

    def receiver_bounds(self, methods):
        columns = {}
        rows = [dict(self.bound_positions(method)) for method in methods]
        for key in dict.fromkeys(key for row in rows for key in row):
            columns[key] = [row.get(key, Any()) for row in rows]
        return columns

    @staticmethod
    def bound_positions(method):
        if method.type_params: return
        seen = {}
        for bound in method.resolved_bounds():
            actual = bound.parameter
            position = seen.get(actual, 0)
            seen[actual] = position + 1
            yield (actual, position), bound.upper

    def eligible(self, method):
        owner = method.definition.defining_class.cls.type().symbol()
        paths = self.behavior.cls.conditions().get(owner)
        if not paths: return self.bit(True)
        accepted = self.bit(False)
        for path in paths:
            accepted = self.emit(arith.OrI(accepted, self.path_matches(path)))
        return accepted

    def path_matches(self, path):
        matched = self.bit(True)
        for bound in path:
            operands = [self.descriptor(bound.parameter), self.descriptor(bound.upper), self.bit(False)]
            holds = self.emit(TypeMatchOp.create(operands=operands, result_types=[BIT]))
            matched = self.emit(arith.AndI(matched, holds))
        return matched

    def candidate(self, method, columns, index):
        self.method = method
        types = list(method.param_types())
        descriptors = [self.descriptor(typ) for typ in types]
        ranks = [self.rank(typ, i, descriptor) for i, (typ, descriptor) in enumerate(zip(types, descriptors))]
        for (actual, _), formals in columns.items():
            source = self.descriptor(actual)
            target = self.descriptor(formals[index])
            types.append(formals[index])
            descriptors.append(target)
            empty = self.emit(llvm.ZeroOp.create(result_types=[PTR]))
            tag = self.emit(llvm.LoadOp(source, PTR))
            operands = [tag, empty, source, target]
            ranks.append(self.emit(TypeRankOp.create(operands=operands, result_types=[INT])))
        matched = self.eligible(method)
        for rank in ranks:
            present = self.emit(arith.Cmpi(rank, self.integer(0), "sge"))
            matched = self.emit(arith.AndI(matched, present))
        return Candidate(types, descriptors, ranks, matched, self.function(method))

    def subtype(self, left, right, a, b):
        if left == right or self.scope.subtype(left, right): return self.bit(True)
        if not get_nested_type_parameters(left) and not get_nested_type_parameters(right): return self.bit(False)
        return self.emit(TypeMatchOp.create(operands=[a, b, self.bit(False)], result_types=[BIT]))

    def precedes(self, new, old):
        narrower, broader, ordered, equal = self.bit(True), self.bit(True), self.bit(False), self.bit(True)
        for index, (left, right) in enumerate(zip(new.types, old.types)):
            a, b = new.descriptors[index], old.descriptors[index]
            narrower = self.emit(arith.AndI(narrower, self.subtype(left, right, a, b)))
            broader = self.emit(arith.AndI(broader, self.subtype(right, left, b, a)))
            earlier = self.emit(arith.Cmpi(new.ranks[index], old.ranks[index], "ult"))
            ordered = self.emit(arith.OrI(ordered, self.emit(arith.AndI(equal, earlier))))
            same = self.emit(arith.Cmpi(new.ranks[index], old.ranks[index], "eq"))
            equal = self.emit(arith.AndI(equal, same))
        strict = self.emit(arith.AndI(narrower, self.emit(arith.XOrI(broader, self.bit(True)))))
        unrelated = self.emit(arith.XOrI(self.emit(arith.OrI(narrower, broader)), self.bit(True)))
        return self.emit(arith.OrI(strict, self.emit(arith.AndI(unrelated, ordered))))

    def better(self, candidate, previous, selected):
        result = self.bit(False)
        for index, old in enumerate(previous):
            active = self.emit(arith.Cmpi(selected, self.integer(index), "eq"))
            preferred = self.emit(arith.AndI(active, self.precedes(candidate, old)))
            result = self.emit(arith.OrI(result, preferred))
        return result

    def select(self, methods):
        self.prepare()
        columns = self.receiver_bounds(methods)
        candidates = [self.candidate(method, columns, i) for i, method in enumerate(methods)]
        best, present = candidates[0].function, candidates[0].matched
        selected = self.integer(0)
        for index, candidate in enumerate(candidates[1:], 1):
            better = self.better(candidate, candidates[:index], selected)
            available = self.emit(arith.OrI(better, self.emit(arith.XOrI(present, self.bit(True)))))
            take = self.emit(arith.AndI(candidate.matched, available))
            best = self.emit(arith.Select(take, candidate.function, best))
            selected = self.emit(arith.Select(take, self.integer(index), selected))
            present = self.emit(arith.OrI(present, candidate.matched))
        return best

    def build(self):
        methods = self.behavior.methods
        result = self.function(methods[0]) if len(methods) == 1 else self.select(methods)
        inputs = [argument.type for argument in self.block.args]
        outputs = [PTR]
        if self.direct:
            declared = self.view.declared if self.view else self.behavior
            output = declared.broad_return_type()
            outputs = [output.base_typ()] if output else []
            signature = builtin.FunctionType.from_lists(inputs, outputs)
            cast = builtin.UnrealizedConversionCastOp.create(operands=[result], result_types=[signature])
            call = func.CallIndirect(self.emit(cast), list(self.block.args), outputs)
            self.emit(call)
            self.emit(func.Return(*call.results))
        else: self.emit(func.Return(result))
        result = func.FuncOp(self.name, (inputs, outputs), self.scope.region)
        result.attributes["passthrough"] = ArrayAttr([StringAttr("alwaysinline")])
        return result


def emit_dispatch(behavior, scope, view, name):
    result = Dispatch(behavior, scope, view, name).build()
    scope.comp_unit.toplevel_ops.append(result)
    scope.region.last_block.add_op(result)
    scope.comp_unit.codegenned.add(name)
