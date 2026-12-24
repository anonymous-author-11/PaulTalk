module attributes {transform.with_named_sequence} {
  transform.named_sequence @__transform_main(%root: !transform.any_op {transform.readonly}) {
    %private = transform.param.constant "private" -> !transform.any_param
    %internal = transform.param.constant #llvm.linkage<internal> -> !transform.any_param
    %errors = transform.structured.match ops{["scf.execute_region"]} attributes {ptalk.cold} in %root : (!transform.any_op) -> !transform.any_op
    %raising, %raises = transform.loop.outline %errors {func_name = "__pt_raise"} : (!transform.any_op) -> (!transform.any_op, !transform.any_op)
    %cold = transform.param.constant ["cold", "noreturn"] -> !transform.any_param
    transform.annotate %raising "passthrough" = %cold : !transform.any_op, !transform.any_param
    transform.annotate %raising "sym_visibility" = %private : !transform.any_op, !transform.any_param
    transform.annotate %raising "llvm.linkage" = %internal : !transform.any_op, !transform.any_param
    // LLVM can inline a dynamic stack allocation once its size is constant.
    // Keep it out of the enclosing function until its callers specialize.
    %frames = transform.structured.match ops{["scf.execute_region"]} attributes {ptalk.frame} in %root : (!transform.any_op) -> !transform.any_op
    %framed, %frame_calls = transform.loop.outline %frames {func_name = "__pt_frame"} : (!transform.any_op) -> (!transform.any_op, !transform.any_op)
    transform.annotate %framed "sym_visibility" = %private : !transform.any_op, !transform.any_param
    transform.annotate %framed "llvm.linkage" = %internal : !transform.any_op, !transform.any_param
    %regions = transform.structured.match ops{["scf.execute_region"]} attributes {ptalk.call} in %root : (!transform.any_op) -> !transform.any_op
    %functions, %calls = transform.loop.outline %regions {func_name = "__pt_call"} : (!transform.any_op) -> (!transform.any_op, !transform.any_op)
    transform.annotate %functions "sym_visibility" = %private : !transform.any_op, !transform.any_param
    transform.annotate %functions "llvm.linkage" = %internal : !transform.any_op, !transform.any_param
    transform.yield
  }
}
