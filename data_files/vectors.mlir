module attributes {transform.with_named_sequence} {
  transform.named_sequence @__transform_main(%root: !transform.any_op {transform.readonly}) {
    // Only these two operations introduce the vector dialect in patterns.mlir.
    // Ordinary functions can go straight through LLVM dialect conversion.
    %vectors = transform.structured.match ops{["vector.broadcast", "vector.from_elements"]} in %root : (!transform.any_op) -> !transform.any_op
    %functions = transform.get_parent_op %vectors {isolated_from_above, deduplicate} : (!transform.any_op) -> !transform.any_op
    %lowered = transform.apply_registered_pass "convert-vector-to-llvm" to %functions : (!transform.any_op) -> !transform.any_op
    transform.yield
  }
}
