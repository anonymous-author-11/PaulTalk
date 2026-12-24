module attributes {transform.with_named_sequence} {
  transform.named_sequence private @require_count(%items: !transform.any_op {transform.readonly}, %want: !transform.param<i64> {transform.readonly}) {
    %n = transform.num_associations %items : (!transform.any_op) -> !transform.param<i64>
    transform.match.param.cmpi eq %n, %want : !transform.param<i64>
    transform.yield
  }
  transform.named_sequence private @require_public(%items: !transform.any_op {transform.readonly}) {
    %one = transform.param.constant 1 : i64 -> !transform.param<i64>
    transform.include @require_count failures(propagate) (%items, %one) : (!transform.any_op, !transform.param<i64>) -> ()
    %parent = transform.get_parent_op %items : (!transform.any_op) -> !transform.any_op
    transform.match.operation_name %parent ["builtin.module"] : !transform.any_op
    transform.yield
  }
  transform.named_sequence private @require_definition(%items: !transform.any_op {transform.readonly}) {
    transform.include @require_public failures(propagate) (%items) : (!transform.any_op) -> ()
    // The walk includes the function itself. A body also has a terminator.
    %body = transform.structured.match in %items : (!transform.any_op) -> !transform.any_op
    %size = transform.num_associations %body : (!transform.any_op) -> !transform.param<i64>
    %one = transform.param.constant 1 : i64 -> !transform.param<i64>
    transform.match.param.cmpi gt %size, %one : !transform.param<i64>
    transform.yield
  }
  transform.named_sequence @__transform_main(%root: !transform.any_op {transform.readonly}) {
    // The lowering module contains the program and the separately supplied specification.
    %modules = transform.structured.match ops{["builtin.module"]} in %root : (!transform.any_op) -> !transform.any_op
    %three = transform.param.constant 3 : i64 -> !transform.param<i64>
    transform.include @require_count failures(propagate) (%modules, %three) : (!transform.any_op, !transform.param<i64>) -> ()
    %tables = transform.structured.match ops{["placeholder.global"]} attributes {ptalk.vtable} in %root : (!transform.any_op) -> !transform.any_op
    %table_count = transform.param.constant ${table_count} : i64 -> !transform.param<i64>
    transform.include @require_count failures(propagate) (%tables, %table_count) : (!transform.any_op, !transform.param<i64>) -> ()
    %entries = transform.structured.match ops{["func.func"]} attributes {ptalk.entry} in %root : (!transform.any_op) -> !transform.any_op
    %entry_count = transform.param.constant ${entry_count} : i64 -> !transform.param<i64>
    transform.include @require_count failures(propagate) (%entries, %entry_count) : (!transform.any_op, !transform.param<i64>) -> ()
    ${declarations}
    transform.yield
  }
}
