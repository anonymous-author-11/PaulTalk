"""Physical field descriptions and stack roots consumed by compaction.ll."""

from xdsl.dialects import llvm
from xdsl.dialects.builtin import DenseIntOrFPElementsAttr, IntegerAttr, IntegerType

import hi
from mid import AllocateOp


class TraceLayout:
    def __init__(self, owner):
        self.slots = [slot.declaration.type_param for slot in owner.stored_type_fields()]
        self.words = [8 * (len(self.slots) + len(owner.hidden_virtual_regions()))]
        for field in owner.stored_data_fields(): self.entry(field.type())
        self.words.append(0)

    def entry(self, typ):
        if isinstance(typ, hi.TypeParameter):
            self.words.extend((4, self.slots.index(typ), 0, 4))
            return
        start = len(self.words)
        layout = hi.tuple_storage(typ.base_typ())
        self.words.extend((self.operation(typ), layout.size, layout.alignment, 4))
        if isinstance(typ, hi.Buffer): self.entry(typ.elem_type)
        if isinstance(typ, hi.Union): self.alternatives(typ)
        if isinstance(typ, hi.Tuple) and not typ.vector_like: self.tuple_members(typ)
        self.words[start + 3] = len(self.words) - start

    def alternatives(self, typ):
        for item in typ.types:
            if not isinstance(item, hi.Nil): self.entry(item)

    def tuple_members(self, typ):
        for item in typ.types:
            if isinstance(item, hi.TypeParameter): self.words.extend((6, 32, 8, 8))
            self.entry(item)
        self.words.append(0)

    @staticmethod
    def operation(typ):
        if isinstance(typ, (hi.Integer, hi.Bool, hi.Float, hi.Nil)): return 1
        if isinstance(typ, hi.FatPtr): return 2
        if isinstance(typ, hi.Buffer): return 3
        if isinstance(typ, hi.Tuple): return 1 if typ.vector_like else 5
        if isinstance(typ, (hi.Union, hi.Any)): return 6
        if isinstance(typ, hi.Function): return 7
        if isinstance(typ, (hi.Coro, hi.Coroutine)): return 9
        return 8

    def emit(self, name):
        count = len(self.words)
        array = llvm.LLVMArrayType.from_size_and_type(count, IntegerType(32))
        data = DenseIntOrFPElementsAttr.tensor_from_list(self.words, IntegerType(32), [count])
        return llvm.GlobalOp(array, "_trace_" + name, "private", constant=True, value=data)


def compact_region(scope, handle, names):
    ptr = llvm.LLVMPointerType.opaque()
    block = scope.region.last_block
    absent = llvm.ZeroOp.create(result_types=[ptr])
    block.add_op(absent)
    roots = []
    for name in names:
        typ = scope.type_table[name]
        descriptor = absent.results[0] if isinstance(typ, hi.FatPtr) else scope.get_parameterization(typ)
        roots.extend((scope.symbol_table[name], descriptor))
        if name in scope.resource_slots: roots.extend((scope.resource_slots[name], descriptor))
    table = AllocateOp.make(llvm.LLVMArrayType.from_size_and_type(len(roots), ptr))
    block.add_op(table)
    for index, value in enumerate(roots):
        slot = llvm.GEPOp(table.results[0], [index], pointee_type=ptr)
        block.add_ops([slot, llvm.StoreOp(value, slot.results[0])])
    count = llvm.ConstantOp(IntegerAttr(len(roots) // 2, 32), IntegerType(32))
    holds = llvm.ConstantOp(IntegerAttr(0, 32), IntegerType(32))
    call = llvm.CallOp("CompactRegion", handle, table.results[0], count.results[0], holds.results[0])
    block.add_ops([count, holds, call])
