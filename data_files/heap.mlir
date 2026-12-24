// GC and bump allocation share one heap. Ordinary calls inherit the continuation
// and have no allocation destinations to pass. Handler entry and resumption
// still install and restore their own continuation frames.
module @heap {
  pdl.pattern @Enter : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %args = pdl.operands
    %enter = pdl.attribute = @EnterRegionFrame
    %op = pdl.operation "llvm.call"(%args : !pdl.range<value>) {"callee" = %enter} -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %none = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      pdl.replace %op with %none
    }
  }
  pdl.pattern @Leave : benefit(1) {
    %previous = pdl.operand
    %ordinary = pdl.attribute
    %op = pdl.operation "mid.restore_output_region_frame"(%previous : !pdl.value) {"ordinary" = %ordinary}
    pdl.rewrite %op { pdl.erase %op }
  }
  pdl.pattern @Inputs : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %op = pdl.operation "mid.region_inputs" -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %none = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      pdl.replace %op with %none
    }
  }
  pdl.pattern @Input : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %op = pdl.operation "mid.region_input" -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %none = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      pdl.replace %op with %none
    }
  }
  pdl.pattern @Cell : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %group = pdl.operand
    %op = pdl.operation "mid.region_load"(%group : !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %none = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      pdl.replace %op with %none
    }
  }
  pdl.pattern @Copy : benefit(1) {
    %args = pdl.operands
    %op = pdl.operation "mid.region_copy"(%args : !pdl.range<value>)
    pdl.rewrite %op { pdl.erase %op }
  }
  pdl.pattern @Capture : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %args = pdl.operands
    %op = pdl.operation "mid.region_capture_group"(%args : !pdl.range<value>) -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %none = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      pdl.replace %op with %none
    }
  }
  // Use the non-null handle supplied by no_region_runtime.ll.
  pdl.pattern @Materialize : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %cell = pdl.operand
    %op = pdl.operation "mid.materialize_region"(%cell : !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %i64 = pdl.type : i64
      %one = pdl.attribute = 1 : i64
      %constant = pdl.operation "arith.constant" {"value" = %one} -> (%i64 : !pdl.type)
      %value = pdl.result 0 of %constant
      %handle = pdl.operation "llvm.inttoptr"(%value : !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %op with %handle
    }
  }
}
