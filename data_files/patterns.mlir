// notes on writing valid PDL
//
// when an operation has no arguments, you omit the parentheses. so "mid.alloc" instead of "mid.alloc"()
// when an operation has no return value, you omit the -> (). so just "llvm.store"(%operand, %alloca_result : !pdl.value, !pdl.value).
// when an operation has multiple arguments, you list all the arguments and then all the types
// like this: pdl.operation "llvm.store"(%operand, %alloca_result : !pdl.value, !pdl.value)
//
// when replacing an op with a return value, you write something like
//
// %alloca_result = pdl.result 0 of %alloca
// pdl.replace %root with (%alloca_result : !pdl.value)
//
// but when replacing an op with no return value, you write something like
//
// pdl.replace %root with %call
// 
// Only ever write a native rewrite pattern or native constraint if it cannot be done in pure PDL
// Even then, only write the narrow part that can't be done in PDL
// 
// pdl.type and pdl.attribute are not interchangeable, so you cannot do something like
//
// %type = pdl.type
// %op = pdl.operation "my.op" {"type" = %type}
//
// because "type" is expecting a pdl.attribute whereas %type is a pdl.type
// instead, you must do something like
//
// %type = pdl.type
// %type_attr = pdl.attribute : %type
// %op = pdl.operation "my.op" {"type" = %type_attr}
//
// patterns with higher benefit get priority when matching
// so more specialized patterns are typically higher benefit
// example: @LowerUnwrapStruct (benefit 2) vs @LowerUnwrapSimple (benefit 1)

#frame_root = #llvm.tbaa_root<id = "coroutine memory">
#data_type = #llvm.tbaa_type_desc<id = "data memory", members = {<#frame_root, 0>}>
#published_type = #llvm.tbaa_type_desc<id = "published memory", members = {<#data_type, 0>}>
#private_type = #llvm.tbaa_type_desc<id = "private", members = {<#published_type, 0>}>
#handle_type = #llvm.tbaa_type_desc<id = "region handle", members = {<#private_type, 0>}>
#handle_tag = #llvm.tbaa_tag<base_type = #handle_type, access_type = #handle_type, offset = 0>
#program_type = #llvm.tbaa_type_desc<id = "program", members = {<#published_type, 0>}>
#program_tag = #llvm.tbaa_tag<base_type = #program_type, access_type = #program_type, offset = 0>
#buffer_type = #llvm.tbaa_type_desc<id = "PaulTalk buffer payload", members = {<#program_type, 0>}>
#buffer_tag = #llvm.tbaa_tag<base_type = #buffer_type, access_type = #buffer_type, offset = 0>
#buffer_header_type = #llvm.tbaa_type_desc<id = "PaulTalk buffer header", members = {<#program_type, 0>}>
#buffer_header_tag = #llvm.tbaa_tag<base_type = #buffer_header_type, access_type = #buffer_header_type, offset = 0>
#field_type = #llvm.tbaa_type_desc<id = "object fields", members = {<#program_type, 0>}>
#field_tag = #llvm.tbaa_tag<base_type = #field_type, access_type = #field_type, offset = 0>
#handler_type = #llvm.tbaa_type_desc<id = "handler values", members = {<#frame_root, 0>}>
#handler_tag = #llvm.tbaa_tag<base_type = #handler_type, access_type = #handler_type, offset = 0>
#state_type = #llvm.tbaa_type_desc<id = "coroutine state", members = {<#published_type, 0>}>
#active_frames_type = #llvm.tbaa_type_desc<id = "active frames", members = {<#frame_root, 0>}>
#active_frame_tag = #llvm.tbaa_tag<base_type = #active_frames_type, access_type = #active_frames_type, offset = 0>
#frame_type = #llvm.tbaa_type_desc<id = "region frame", members = {<#active_frames_type, 0>}>
#frame_tag = #llvm.tbaa_tag<base_type = #frame_type, access_type = #frame_type, offset = 0>
module @patterns {
  pdl.pattern @CreateObject : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %fat = pdl.type : !llvm.struct<(ptr, ptr, i64, i32, i32)>
    %region = pdl.operand : %ptr
    %vtable = pdl.operand : %ptr
    %parameters = pdl.operands
    %root = pdl.operation "layout.new_object"(%region, %vtable, %parameters : !pdl.value, !pdl.value, !pdl.range<value>) -> (%fat : !pdl.type)
    pdl.rewrite %root {
      %i32 = pdl.type : i32
      %i64 = pdl.type : i64
      %pair = pdl.type : !llvm.struct<(i64, i64)>
      %table = pdl.operation "mid.parameterizations_array"(%vtable, %parameters : !pdl.value, !pdl.range<value>) -> (%ptr : !pdl.type)
      %descriptor = pdl.result 0 of %table
      %layout = pdl.operation "mid.data_size"(%descriptor : !pdl.value) -> (%pair : !pdl.type)
      %size_align = pdl.result 0 of %layout
      %zero = pdl.attribute = array<i64: 0>
      %one = pdl.attribute = array<i64: 1>
      %three = pdl.attribute = array<i64: 3>
      %four = pdl.attribute = array<i64: 4>
      %size_op = pdl.operation "llvm.extractvalue"(%size_align : !pdl.value) {"position" = %zero} -> (%i64 : !pdl.type)
      %size = pdl.result 0 of %size_op
      %allocate = pdl.attribute = @Allocate
      %segments = pdl.attribute = array<i32: 2, 0>
      %bundles = pdl.attribute = array<i32>
      %alloc = pdl.operation "placeholder.call"(%region, %size : !pdl.value, !pdl.value) {"callee" = %allocate, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%ptr : !pdl.type)
      %data = pdl.result 0 of %alloc
      %region_id = pdl.attribute = @RegionId
      %single = pdl.attribute = array<i32: 1, 0>
      %id_op = pdl.operation "placeholder.call"(%region : !pdl.value) {"callee" = %region_id, "operandSegmentSizes" = %single, "op_bundle_sizes" = %bundles} -> (%i32 : !pdl.type)
      %id = pdl.result 0 of %id_op
      %header = pdl.apply_native_rewrite "vtable_buffer_size" : !pdl.attribute
      %offset_op = pdl.operation "llvm.mlir.constant" {"value" = %header} -> (%i32 : !pdl.type)
      %offset = pdl.result 0 of %offset_op
      %empty = pdl.operation "llvm.mlir.zero" -> (%fat : !pdl.type)
      %base = pdl.result 0 of %empty
      %typed = pdl.operation "llvm.insertvalue"(%base, %vtable : !pdl.value, !pdl.value) {"position" = %zero} -> (%fat : !pdl.type)
      %a = pdl.result 0 of %typed
      %backed = pdl.operation "llvm.insertvalue"(%a, %data : !pdl.value, !pdl.value) {"position" = %one} -> (%fat : !pdl.type)
      %b = pdl.result 0 of %backed
      %view = pdl.operation "llvm.insertvalue"(%b, %offset : !pdl.value, !pdl.value) {"position" = %three} -> (%fat : !pdl.type)
      %c = pdl.result 0 of %view
      %result = pdl.operation "llvm.insertvalue"(%c, %id : !pdl.value, !pdl.value) {"position" = %four} -> (%fat : !pdl.type)
      pdl.replace %root with %result
    }
  }
  pdl.pattern @BufferRegion : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %input = pdl.operand
    %root = pdl.operation "mid.region_of_buffer"(%input : !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %load = pdl.operation "llvm.load"(%input : !pdl.value) -> (%ptr : !pdl.type)
      %payload = pdl.result 0 of %load
      %i8 = pdl.attribute = i8
      %offset = pdl.attribute = array<i32: -8>
      %gep = pdl.operation "llvm.getelementptr"(%payload : !pdl.value) {"elem_type" = %i8, "rawConstantIndices" = %offset} -> (%ptr : !pdl.type)
      %header = pdl.result 0 of %gep
      %callee = pdl.attribute = @buffer_region
      %segments = pdl.attribute = array<i32: 1, 0>
      %bundles = pdl.attribute = array<i32>
      %tag = pdl.attribute = [#buffer_header_tag]
      %call = pdl.operation "placeholder.call"(%header : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles, "tbaa" = %tag} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerTailEntry : benefit(1) {
    %value = pdl.operand
    %method = pdl.attribute
    %result_type = pdl.type
    %root = pdl.operation "mid.tail_entry"(%value : !pdl.value) {"method" = %method} -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %ptr = pdl.type : !llvm.ptr
      %schema = pdl.type : !llvm.struct<(ptr, ptr, i64, i32, i32)>
      %unwrap = pdl.operation "mid.unwrap"(%value : !pdl.value) -> (%schema : !pdl.type)
      %raw = pdl.result 0 of %unwrap
      %position = pdl.attribute = array<i64: 1>
      %extract = pdl.operation "llvm.extractvalue"(%raw : !pdl.value) {"position" = %position} -> (%ptr : !pdl.type)
      %body = pdl.result 0 of %extract
      %address = pdl.operation "mid.addr_of" {"global_name" = %method} -> (%ptr : !pdl.type)
      %function = pdl.result 0 of %address
      %callee = pdl.attribute = @EffectTailEnter
      %segments = pdl.attribute = array<i32: 2, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "llvm.call"(%function, %body : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%result_type : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerTailResume : benefit(1) {
    %body = pdl.operand
    %token = pdl.operand
    %root = pdl.operation "mid.tail_resume"(%body, %token : !pdl.value, !pdl.value)
    pdl.rewrite %root {
      %callee = pdl.attribute = @EffectTailResume
      %segments = pdl.attribute = array<i32: 2, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "llvm.call"(%body, %token : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles}
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerHandlerLoad : benefit(2) {
    %typ = pdl.type
    %address = pdl.operand
    %marker = pdl.attribute = unit
    %root = pdl.operation "llvm.load"(%address : !pdl.value) {"handler_value" = %marker} -> (%typ : !pdl.type)
    pdl.rewrite %root {
      %tag = pdl.attribute = [#handler_tag]
      %load = pdl.operation "llvm.load"(%address : !pdl.value) {"tbaa" = %tag} -> (%typ : !pdl.type)
      pdl.replace %root with %load
    }
  }

  pdl.pattern @LowerHandlerStore : benefit(2) {
    %value = pdl.operand
    %address = pdl.operand
    %marker = pdl.attribute = unit
    %root = pdl.operation "llvm.store"(%value, %address : !pdl.value, !pdl.value) {"handler_value" = %marker}
    pdl.rewrite %root {
      %tag = pdl.attribute = [#handler_tag]
      %store = pdl.operation "llvm.store"(%value, %address : !pdl.value, !pdl.value) {"tbaa" = %tag}
      pdl.replace %root with %store
    }
  }

  pdl.pattern @LowerPrivateRegionHandle : benefit(2) {
    %value = pdl.operand
    %address = pdl.operand
    %marker = pdl.attribute = unit
    %root = pdl.operation "llvm.store"(%value, %address : !pdl.value, !pdl.value) {"private_region" = %marker}
    pdl.rewrite %root {
      %tag = pdl.attribute = [#handle_tag]
      %store = pdl.operation "llvm.store"(%value, %address : !pdl.value, !pdl.value) {"tbaa" = %tag}
      pdl.replace %root with %store
    }
  }

  pdl.pattern @LowerWrap : benefit(1) {
  	%operand_type = pdl.type
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand : %operand_type
    %root = pdl.operation "mid.wrap"(%operand : !pdl.value) -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %operand_type_attr = pdl.apply_native_rewrite "type_to_type_attr"(%operand_type : !pdl.type) : !pdl.attribute
      %alloca = pdl.operation "mid.alloc" {"typ" = %operand_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %store = pdl.operation "llvm.store"(%operand, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerAllocate : benefit(1) {
    %typ_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.alloc" {"typ" = %typ_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %i32_type = pdl.type : i32
      %one_attr = pdl.attribute = 1
      %alloca_size = pdl.operation "llvm.mlir.constant" {"value" = %one_attr} -> (%i32_type : !pdl.type)
      %alloca_size_result = pdl.result 0 of %alloca_size
      %alloca = pdl.operation "llvm.alloca"(%alloca_size_result : !pdl.value) {"elem_type" = %typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @HoistAlloca : benefit(1) {
    %typ_attr = pdl.attribute
    %size = pdl.operand
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "llvm.alloca"(%size : !pdl.value) {"elem_type" = %typ_attr} -> (%ptr_type : !pdl.type)
    pdl.apply_native_constraint "can_hoist_alloca"(%root : !pdl.operation)
    pdl.rewrite %root {
      pdl.apply_native_rewrite "hoist_alloca"(%root : !pdl.operation)
    }
  }
  pdl.pattern @FixBoolLoad : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %i1_type = pdl.type : i1
    %i8_type = pdl.type : i8
    %ptr = pdl.operand : %ptr_type
    %root = pdl.operation "llvm.load"(%ptr : !pdl.value) -> (%i1_type : !pdl.type)
    pdl.rewrite %root {
      %load = pdl.operation "llvm.load"(%ptr : !pdl.value) -> (%i8_type : !pdl.type)
      %byte = pdl.result 0 of %load
      %trunc = pdl.operation "llvm.trunc"(%byte : !pdl.value) -> (%i1_type : !pdl.type)
      pdl.replace %root with %trunc
    }
  }
  pdl.pattern @FixBoolStore : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %i1_type = pdl.type : i1
    %i8_type = pdl.type : i8
    %bool = pdl.operand : %i1_type
    %ptr = pdl.operand : %ptr_type
    %root = pdl.operation "llvm.store"(%bool, %ptr : !pdl.value, !pdl.value)
    pdl.rewrite %root {
      %zext = pdl.operation "llvm.zext"(%bool : !pdl.value) -> (%i8_type : !pdl.type)
      %byte = pdl.result 0 of %zext
      %store = pdl.operation "llvm.store"(%byte, %ptr : !pdl.value, !pdl.value)
      pdl.replace %root with %store
    }
  }
  pdl.pattern @LowerAddrOf : benefit(1) {
    %global_name_attr = pdl.attribute
    %result_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.addr_of" {"global_name" = %global_name_attr} -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %addr_of = pdl.operation "placeholder.addressof" {"global_name" = %global_name_attr} -> (%result_type : !pdl.type)
      %addr_of_result = pdl.result 0 of %addr_of
      pdl.replace %root with (%addr_of_result : !pdl.value)
    }
  }
  pdl.pattern @LowerInvariant : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %ptr = pdl.operand : %ptr_type
    %num_bytes_attr = pdl.attribute
    %result_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.invariant"(%ptr : !pdl.value) {"num_bytes" = %num_bytes_attr} -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %i64_type = pdl.type : i64
      %ptr_size = pdl.operation "immarg.constant" {"value" = %num_bytes_attr} -> (%i64_type : !pdl.type)
      %ptr_size_result = pdl.result 0 of %ptr_size
      %intrin = pdl.attribute = "llvm.invariant.start.p0"
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %invariant = pdl.operation "llvm.call_intrinsic"(%ptr_size_result, %ptr : !pdl.value, !pdl.value) {"intrin" = %intrin, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%result_type : !pdl.type)
      %invariant_result = pdl.result 0 of %invariant
      pdl.replace %root with (%invariant_result : !pdl.value)
    }
  }
  pdl.pattern @LowerTypeSizeParameterized : benefit(2) {
    %parameterization = pdl.operand
    %typ = pdl.attribute
    %i64 = pdl.type : i64
    %root = pdl.operation "mid.type_size"(%parameterization : !pdl.value) {"typ" = %typ} -> (%i64 : !pdl.type)
    pdl.rewrite %root {
      %pair = pdl.type : !llvm.struct<(i64, i64)>
      %layout = pdl.operation "mid.size"(%parameterization : !pdl.value) -> (%pair : !pdl.type)
      %layout_result = pdl.result 0 of %layout
      %position = pdl.attribute = array<i64: 0>
      %size = pdl.operation "placeholder.extractvalue"(%layout_result : !pdl.value) {"position" = %position} -> (%i64 : !pdl.type)
      pdl.replace %root with %size
    }
  }
  pdl.pattern @LowerTypeSize : benefit(1) {
    %typ_attr = pdl.attribute
    %i64_type = pdl.type : i64
    %ptr_type = pdl.type : !llvm.ptr
    %result_type = pdl.type : i64
    %root = pdl.operation "mid.type_size" {"typ" = %typ_attr} -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %null = pdl.operation "llvm.mlir.zero" -> (%ptr_type : !pdl.type)
      %null_result = pdl.result 0 of %null
      %indices = pdl.attribute = array<i32: 1>
      %gep = pdl.operation "llvm.getelementptr"(%null_result : !pdl.value) {"elem_type" = %typ_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %i64_attr = pdl.attribute = i64
      %ptrtoint = pdl.operation "llvm.ptrtoint"(%gep_result : !pdl.value) {"type" = %i64_attr} -> (%result_type : !pdl.type)
      %ptrtoint_result = pdl.result 0 of %ptrtoint
      pdl.replace %root with (%ptrtoint_result : !pdl.value)
    }
  }
  pdl.pattern @LowerSize : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %ptr_type_attr = pdl.attribute = !llvm.ptr
    %size_alignment_tuple = pdl.type : !llvm.struct<(i64, i64)>
    %parameterization = pdl.operand
    %root = pdl.operation "mid.size"(%parameterization : !pdl.value) -> (%size_alignment_tuple : !pdl.type)
    pdl.rewrite %root {
      %invariant = pdl.attribute = unit
      %vptr = pdl.operation "llvm.load"(%parameterization : !pdl.value) {"invariant" = %invariant} -> (%ptr_type : !pdl.type)
      %vptr_result = pdl.result 0 of %vptr
      %indices = pdl.attribute = array<i32: 9>
      %gep = pdl.operation "llvm.getelementptr"(%vptr_result : !pdl.value) {"elem_type" = %ptr_type_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %size_fn = pdl.operation "llvm.load"(%gep_result : !pdl.value) {"invariant" = %invariant} -> (%ptr_type : !pdl.type)
      %size_fn_result = pdl.result 0 of %size_fn
      %callee = pdl.attribute = @size_wrapper
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%size_fn_result, %parameterization : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%size_alignment_tuple : !pdl.type)
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerDataSize : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %ptr_type_attr = pdl.attribute = !llvm.ptr
    %size_alignment_tuple = pdl.type : !llvm.struct<(i64, i64)>
    %parameterization = pdl.operand
    %root = pdl.operation "mid.data_size"(%parameterization : !pdl.value) -> (%size_alignment_tuple : !pdl.type)
    pdl.rewrite %root {
      %vptr = pdl.operation "llvm.load"(%parameterization : !pdl.value) -> (%ptr_type : !pdl.type)
      %vptr_result = pdl.result 0 of %vptr
      %indices = pdl.attribute = array<i32: 6>
      %gep = pdl.operation "llvm.getelementptr"(%vptr_result : !pdl.value) {"elem_type" = %ptr_type_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %data_size_fn = pdl.operation "llvm.load"(%gep_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %data_size_fn_result = pdl.result 0 of %data_size_fn
      %callee = pdl.attribute = @size_wrapper
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%data_size_fn_result, %parameterization : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%size_alignment_tuple : !pdl.type)
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerBoxCall : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %ptr_type_attr = pdl.attribute = !llvm.ptr
    %box_type = pdl.type : !llvm.struct<(ptr, i192)>
    %ptr = pdl.operand : %ptr_type
    %parameterization = pdl.operand : %ptr_type
    %root = pdl.operation "mid.box_call"(%ptr, %parameterization : !pdl.value, !pdl.value) -> (%box_type : !pdl.type)
    pdl.rewrite %root {
      %vptr = pdl.operation "llvm.load"(%parameterization : !pdl.value) -> (%ptr_type : !pdl.type)
      %vptr_result = pdl.result 0 of %vptr
      %indices = pdl.attribute = array<i32: 7>
      %gep = pdl.operation "llvm.getelementptr"(%vptr_result : !pdl.value) {"elem_type" = %ptr_type_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %box_fn = pdl.operation "llvm.load"(%gep_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %box_fn_result = pdl.result 0 of %box_fn
      %callee = pdl.attribute = @box_wrapper
      %opsegsize = pdl.attribute = array<i32: 3, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%box_fn_result, %ptr, %parameterization : !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%box_type : !pdl.type)
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerUnboxCall : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %ptr_type_attr = pdl.attribute = !llvm.ptr
    %box_type = pdl.type : !llvm.struct<(ptr, i192)>
    %value = pdl.operand : %box_type
    %ptr = pdl.operand : %ptr_type
    %parameterization = pdl.operand : %ptr_type
    %root = pdl.operation "mid.unbox_call"(%value, %parameterization, %ptr : !pdl.value, !pdl.value, !pdl.value)
    pdl.rewrite %root {
      %vptr = pdl.operation "llvm.load"(%parameterization : !pdl.value) -> (%ptr_type : !pdl.type)
      %vptr_result = pdl.result 0 of %vptr
      %indices = pdl.attribute = array<i32: 8>
      %gep = pdl.operation "llvm.getelementptr"(%vptr_result : !pdl.value) {"elem_type" = %ptr_type_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %unbox_fn = pdl.operation "llvm.load"(%gep_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %unbox_fn_result = pdl.result 0 of %unbox_fn
      %callee = pdl.attribute = @buffer_unbox
      %opsegsize = pdl.attribute = array<i32: 4, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %tbaa = pdl.attribute = [#program_tag]
      %call = pdl.operation "placeholder.call"(%unbox_fn_result, %value, %parameterization, %ptr : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize, "tbaa" = %tbaa}
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerBoundUnion : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %ptr_attr = pdl.attribute = !llvm.ptr
    %i64 = pdl.type : i64
    %i1 = pdl.type : i1
    %box = pdl.type : !llvm.struct<(ptr, i192)>
    %value = pdl.operand : %ptr
    %parameterization = pdl.operand : %ptr
    %typ = pdl.attribute
    %root = pdl.operation "mid.bound_union"(%value, %parameterization : !pdl.value, !pdl.value) {"typ" = %typ} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %storage = pdl.operation "mid.alloc" {"typ" = %typ} -> (%ptr : !pdl.type)
      %storage_value = pdl.result 0 of %storage
      %tag = pdl.operation "llvm.load"(%parameterization : !pdl.value) -> (%ptr : !pdl.type)
      %tag_value = pdl.result 0 of %tag
      %tag_store = pdl.operation "llvm.store"(%tag_value, %storage_value : !pdl.value, !pdl.value)
      %payload_index = pdl.attribute = array<i32: 1>
      %payload = pdl.operation "llvm.getelementptr"(%storage_value : !pdl.value) {"elem_type" = %ptr_attr, "rawConstantIndices" = %payload_index} -> (%ptr : !pdl.type)
      %payload_value = pdl.result 0 of %payload

      // References and native unions already include their tag; other values need it prepended.
      %box_index = pdl.attribute = array<i32: 7>
      %box_slot = pdl.operation "llvm.getelementptr"(%tag_value : !pdl.value) {"elem_type" = %ptr_attr, "rawConstantIndices" = %box_index} -> (%ptr : !pdl.type)
      %box_slot_value = pdl.result 0 of %box_slot
      %box_fn = pdl.operation "llvm.load"(%box_slot_value : !pdl.value) -> (%ptr : !pdl.type)
      %box_fn_value = pdl.result 0 of %box_fn
      %default_name = pdl.attribute = @_box_Default
      %default = pdl.operation "mid.addr_of" {"global_name" = %default_name} -> (%ptr : !pdl.type)
      %default_value = pdl.result 0 of %default
      %union_name = pdl.attribute = @union_typ
      %union = pdl.operation "mid.addr_of" {"global_name" = %union_name} -> (%ptr : !pdl.type)
      %union_value = pdl.result 0 of %union
      %box_int = pdl.operation "llvm.ptrtoint"(%box_fn_value : !pdl.value) -> (%i64 : !pdl.type)
      %box_number = pdl.result 0 of %box_int
      %default_int = pdl.operation "llvm.ptrtoint"(%default_value : !pdl.value) -> (%i64 : !pdl.type)
      %default_number = pdl.result 0 of %default_int
      %tag_int = pdl.operation "llvm.ptrtoint"(%tag_value : !pdl.value) -> (%i64 : !pdl.type)
      %tag_number = pdl.result 0 of %tag_int
      %union_int = pdl.operation "llvm.ptrtoint"(%union_value : !pdl.value) -> (%i64 : !pdl.type)
      %union_number = pdl.result 0 of %union_int
      %eq = pdl.attribute = 0 : i64
      %reference = pdl.operation "arith.cmpi"(%box_number, %default_number : !pdl.value, !pdl.value) {"predicate" = %eq} -> (%i1 : !pdl.type)
      %reference_value = pdl.result 0 of %reference
      %native_union = pdl.operation "arith.cmpi"(%tag_number, %union_number : !pdl.value, !pdl.value) {"predicate" = %eq} -> (%i1 : !pdl.type)
      %native_union_value = pdl.result 0 of %native_union
      %tagged = pdl.operation "arith.ori"(%reference_value, %native_union_value : !pdl.value, !pdl.value) -> (%i1 : !pdl.type)
      %tagged_value = pdl.result 0 of %tagged
      %destination = pdl.operation "arith.select"(%tagged_value, %storage_value, %payload_value : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      %destination_value = pdl.result 0 of %destination
      %input = pdl.operation "mid.unwrap"(%value : !pdl.value) -> (%box : !pdl.type)
      %input_value = pdl.result 0 of %input
      %unpack = pdl.operation "mid.unbox_call"(%input_value, %parameterization, %destination_value : !pdl.value, !pdl.value, !pdl.value)
      pdl.replace %root with (%storage_value : !pdl.value)
    }
  }
  pdl.pattern @LowerTypeAlignment : benefit(1) {
    %typ_attr = pdl.attribute
    %i64_type = pdl.type : i64
    %ptr_type = pdl.type : !llvm.ptr
    %result_type = pdl.type : i64
    %root = pdl.operation "mid.type_alignment" {"typ" = %typ_attr} -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %byte = pdl.attribute = i8
      %struct_type_attr = pdl.apply_native_rewrite "make_struct"(%byte, %typ_attr : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %null = pdl.operation "llvm.mlir.zero" -> (%ptr_type : !pdl.type)
      %null_result = pdl.result 0 of %null
      %indices = pdl.attribute = array<i32: 0, 1>
      %gep = pdl.operation "llvm.getelementptr"(%null_result : !pdl.value) {"elem_type" = %struct_type_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %i64_attr = pdl.attribute = i64
      %ptrtoint = pdl.operation "llvm.ptrtoint"(%gep_result : !pdl.value) {"type" = %i64_attr} -> (%result_type : !pdl.type)
      %ptrtoint_result = pdl.result 0 of %ptrtoint
      pdl.replace %root with (%ptrtoint_result : !pdl.value)
    }
  }
  pdl.pattern  @LowerSetupException: benefit(1) {
    %argc = pdl.operand
    %argv = pdl.operand
    %root = pdl.operation "mid.setup_exception"(%argc, %argv : !pdl.value, !pdl.value)
    pdl.rewrite %root {
      %callee = pdl.attribute = @setup_landing_pad
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%argc, %argv : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize}
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerSubtype : benefit(1) {
    %subtype_inner_type = pdl.type : !llvm.ptr
    %subtype_inner = pdl.operand : %subtype_inner_type
    %tbl_size_type = pdl.type : i64
    %tbl_size = pdl.operand : %tbl_size_type
    %hash_coef_type = pdl.type : i64
    %hash_coef = pdl.operand : %hash_coef_type
    %cand_id_type = pdl.type : i64
    %cand_id = pdl.operand : %cand_id_type
    %candidate_type = pdl.type : i64
    %candidate = pdl.operand : %candidate_type
    %supertype_tbl_type = pdl.type : !llvm.ptr
    %supertype_tbl = pdl.operand : %supertype_tbl_type
    %i1_type = pdl.type : i1
    %root = pdl.operation "mid.subtype"(%subtype_inner, %tbl_size, %hash_coef, %cand_id, %candidate, %supertype_tbl : !pdl.value, !pdl.value, !pdl.value, !pdl.value, !pdl.value, !pdl.value) -> (%i1_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @subtype_test_wrapper
      %opsegsize = pdl.attribute = array<i32: 6, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%subtype_inner, %tbl_size, %hash_coef, %cand_id, %candidate, %supertype_tbl : !pdl.value, !pdl.value, !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%i1_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerAnointTrampoline : benefit(1) {
    %tramp_type = pdl.type : !llvm.ptr
    %tramp = pdl.operand : %tramp_type
    %root = pdl.operation "mid.anoint_trampoline"(%tramp : !pdl.value)
    pdl.rewrite %root {
      %callee = pdl.attribute = @anoint_trampoline
      %opsegsize = pdl.attribute = array<i32: 1, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%tramp : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize}
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerTrampoline : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %function = pdl.operand
    %context = pdl.operand
    %region = pdl.operands
    %root = pdl.operation "mid.trampoline"(%function, %context, %region : !pdl.value, !pdl.value, !pdl.range<value>) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      // LLVM's x86-64 trampoline embeds its context pointer at byte 12.
      // Four leading bytes align that pointer for the conservative collector.
      %type = pdl.attribute = !llvm.array<28 x i8>
      %storage = pdl.operation "mid.malloc"(%region : !pdl.range<value>) {"typ" = %type} -> (%ptr : !pdl.type)
      %base = pdl.result 0 of %storage
      %byte = pdl.attribute = i8
      %offset = pdl.attribute = array<i32: 4>
      %code = pdl.operation "llvm.getelementptr"(%base : !pdl.value) {"elem_type" = %byte, "rawConstantIndices" = %offset} -> (%ptr : !pdl.type)
      %address = pdl.result 0 of %code
      %anoint = pdl.operation "mid.anoint_trampoline"(%address : !pdl.value)
      %init_name = pdl.attribute = "llvm.init.trampoline"
      %init_segments = pdl.attribute = array<i32: 3, 0>
      %bundles = pdl.attribute = array<i32>
      %init = pdl.operation "llvm.call_intrinsic"(%address, %function, %context : !pdl.value, !pdl.value, !pdl.value) {"intrin" = %init_name, "operandSegmentSizes" = %init_segments, "op_bundle_sizes" = %bundles}
      %adjust_name = pdl.attribute = @adjust_trampoline
      %adjust_segments = pdl.attribute = array<i32: 1, 0>
      %adjust = pdl.operation "llvm.call"(%address : !pdl.value) {"callee" = %adjust_name, "operandSegmentSizes" = %adjust_segments, "op_bundle_sizes" = %bundles} -> (%ptr : !pdl.type)
      %size = pdl.attribute = 24 : i64
      %invariant = pdl.operation "mid.invariant"(%address : !pdl.value) {"num_bytes" = %size} -> (%ptr : !pdl.type)
      pdl.replace %root with %adjust
    }
  }
  pdl.pattern @LowerNext : benefit(1) {
    %operand_type = pdl.type : !llvm.ptr
    %operand = pdl.operand : %operand_type
    %result_type = pdl.type : i32
    %root = pdl.operation "mid.next"(%operand : !pdl.value) -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %one_attr = pdl.attribute = 1
      %i32_type = pdl.type : i32
      %i32_attr = pdl.attribute = i32
      %one = pdl.operation "llvm.mlir.constant" {"value" = %one_attr} -> (%i32_type : !pdl.type)
      %one_result = pdl.result 0 of %one
      %load = pdl.operation "llvm.load"(%operand : !pdl.value) {"type" = %i32_attr} -> (%i32_type : !pdl.type)
      %load_result = pdl.result 0 of %load
      %overflow = pdl.attribute = #arith.overflow<none>
      %inc = pdl.operation "arith.addi"(%load_result, %one_result : !pdl.value, !pdl.value) {"overflowFlags" = %overflow} -> (%i32_type : !pdl.type)
      %inc_result = pdl.result 0 of %inc
      %store = pdl.operation "llvm.store"(%inc_result, %operand : !pdl.value, !pdl.value)
      pdl.replace %root with (%load_result : !pdl.value)
    }
  }
  pdl.pattern @LowerGlobalStr : benefit(1) {
    %sym_name_attr = pdl.attribute
    %str_type = pdl.attribute
    %value_attr = pdl.attribute
    %root = pdl.operation "mid.globalstr" {"sym_name" = %sym_name_attr, "str_type" = %str_type, "value" = %value_attr}
    pdl.rewrite %root {
      %linkage = pdl.attribute = #llvm.linkage<linkonce_odr>
      %constant = pdl.attribute = unit
      %zero = pdl.attribute = 0
      %global_string = pdl.operation "placeholder.global" {"sym_name" = %sym_name_attr, "global_type" = %str_type, "value" = %value_attr, "linkage" = %linkage, "constant" = %constant}
      %with_region = pdl.apply_native_rewrite "add_region"(%global_string : !pdl.operation) : !pdl.operation
      pdl.erase %global_string
      pdl.erase %root
    }
  }
  pdl.pattern @LowerExternalTypeDef : benefit(1) {
    %class_name_attr = pdl.attribute
    %root = pdl.operation "mid.external_typedef" {"class_name" = %class_name_attr}
    pdl.rewrite %root {
      %vtbl_type = pdl.apply_native_rewrite "vtable_type"(%class_name_attr : !pdl.attribute) : !pdl.attribute
      %linkage = pdl.attribute = #llvm.linkage<external>
      %constant = pdl.attribute = unit
      %class_glob = pdl.operation "placeholder.global" {"sym_name" = %class_name_attr, "global_type" = %vtbl_type, "linkage" = %linkage, "constant" = %constant}
      %with_region = pdl.apply_native_rewrite "add_region"(%class_glob : !pdl.operation) : !pdl.operation
      pdl.erase %class_glob
      pdl.erase %root
    }
  }
  pdl.pattern @LowerPrintfDecl : benefit(1) {
    %root = pdl.operation "mid.printf_decl"
    pdl.rewrite %root {
      %printf_type_attr = pdl.attribute = !llvm.func<i32 (!llvm.ptr, ...)>
      %sym_name = pdl.attribute = "printf"
      %linkage = pdl.attribute = #llvm.linkage<external>
      %printf_memory = pdl.attribute = #llvm.memory_effects<other = none, argMem = readwrite, inaccessibleMem = readwrite>
      %printf_decl = pdl.operation "llvm.func" {"sym_name" = %sym_name, "function_type" = %printf_type_attr, "linkage" = %linkage, "memory_effects" = %printf_memory}
      %with_region = pdl.apply_native_rewrite "add_region"(%printf_decl : !pdl.operation) : !pdl.operation
      %puts_type_attr = pdl.attribute = !llvm.func<i32 (!llvm.ptr)>
      %puts_name = pdl.attribute = "puts"
      %puts_memory = pdl.attribute = #llvm.memory_effects<other = none, argMem = read, inaccessibleMem = readwrite>
      %puts_decl = pdl.operation "llvm.func" {"sym_name" = %puts_name, "function_type" = %puts_type_attr, "linkage" = %linkage, "memory_effects" = %puts_memory}
      %puts_with_region = pdl.apply_native_rewrite "add_region"(%puts_decl : !pdl.operation) : !pdl.operation
      pdl.erase %printf_decl
      pdl.erase %puts_decl
      pdl.erase %root
    }
  }
  pdl.pattern @LowerPrintString : benefit(1) {
    %address = pdl.operand
    %i32 = pdl.type : i32
    %root = pdl.operation "mid.print_string"(%address : !pdl.value) -> (%i32 : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @puts
      %segments = pdl.attribute = array<i32: 1, 0>
      %bundles = pdl.attribute = array<i32>
      %effects = pdl.attribute = #llvm.memory_effects<other = none, argMem = read, inaccessibleMem = readwrite>
      %tag = pdl.attribute = [#buffer_tag]
      %call = pdl.operation "llvm.call"(%address : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles, "memory_effects" = %effects, "tbaa" = %tag} -> (%i32 : !pdl.type)
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerPrintf : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %format_ptr = pdl.operand : %ptr_type
    %msg = pdl.operands
    %i32_type = pdl.type : i32
    %root = pdl.operation "mid.printf"(%format_ptr, %msg : !pdl.value, !pdl.range<value>) -> (%i32_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @printf
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %callee_type = pdl.attribute = !llvm.func<i32 (!llvm.ptr, ...)>
      %effects = pdl.attribute = #llvm.memory_effects<other = none, argMem = readwrite, inaccessibleMem = readwrite>
      %call = pdl.operation "llvm.call"(%format_ptr, %msg : !pdl.value, !pdl.range<value>) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize, "var_callee_type" = %callee_type, "memory_effects" = %effects} -> (%i32_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerUtilsAPI : benefit(1) {
    %root = pdl.operation "mid.utils_api"
    %i64_type = pdl.type : i64
    %i32_type = pdl.type : i32
    %i1_type = pdl.type : i1
    %opaque_ptr_type = pdl.type : !llvm.ptr
    pdl.rewrite %root {
      
      %malloc = pdl.attribute = "bump_malloc"
      %func_type_attr0 = pdl.attribute = !llvm.func<ptr  (i64)>
      %linkage = pdl.attribute = #llvm.linkage<external>
      %malloc_decl = pdl.operation "llvm.func" {"sym_name" = %malloc, "function_type" = %func_type_attr0, "linkage" = %linkage}
      %malloc_with_region = pdl.apply_native_rewrite "add_region"(%malloc_decl : !pdl.operation) : !pdl.operation
      pdl.erase %malloc_decl

      %new_type = pdl.attribute = "new_type"
      %new_type_signature = pdl.attribute = !llvm.func<ptr (ptr, i64)>
      %new_type_decl = pdl.operation "llvm.func" {"sym_name" = %new_type, "function_type" = %new_type_signature, "linkage" = %linkage}
      %new_type_region = pdl.apply_native_rewrite "add_region"(%new_type_decl : !pdl.operation) : !pdl.operation
      pdl.erase %new_type_decl

      %invariant_load = pdl.attribute = "invariant_load"
      %func_type_attr_invariant_load = pdl.attribute = !llvm.func<ptr (ptr)>
      %invariant_load_decl = pdl.operation "llvm.func" {"sym_name" = %invariant_load, "function_type" = %func_type_attr_invariant_load, "linkage" = %linkage}
      %invariant_load_with_region = pdl.apply_native_rewrite "add_region"(%invariant_load_decl : !pdl.operation) : !pdl.operation
      pdl.erase %invariant_load_decl
      %buffer_region = pdl.attribute = "buffer_region"
      %buffer_region_type = pdl.attribute = !llvm.func<ptr (ptr)>
      %buffer_region_decl = pdl.operation "llvm.func" {"sym_name" = %buffer_region, "function_type" = %buffer_region_type, "linkage" = %linkage}
      %buffer_region_body = pdl.apply_native_rewrite "add_region"(%buffer_region_decl : !pdl.operation) : !pdl.operation
      pdl.erase %buffer_region_decl

      %tuple_box = pdl.attribute = "TupleBoxStorage"
      %tuple_box_type = pdl.attribute = !llvm.func<ptr (ptr, i64, ptr)>
      %tuple_box_decl = pdl.operation "llvm.func" {"sym_name" = %tuple_box, "function_type" = %tuple_box_type, "linkage" = %linkage}
      %tuple_box_body = pdl.apply_native_rewrite "add_region"(%tuple_box_decl : !pdl.operation) : !pdl.operation
      pdl.erase %tuple_box_decl
      %tuple_data = pdl.attribute = "TupleData"
      %tuple_data_type = pdl.attribute = !llvm.func<ptr (ptr, i64)>
      %tuple_data_decl = pdl.operation "llvm.func" {"sym_name" = %tuple_data, "function_type" = %tuple_data_type, "linkage" = %linkage}
      %tuple_data_body = pdl.apply_native_rewrite "add_region"(%tuple_data_decl : !pdl.operation) : !pdl.operation
      pdl.erase %tuple_data_decl

      %free = pdl.attribute = "free"
      %func_type_attr_free = pdl.attribute = !llvm.func<void  (ptr)>
      %free_decl = pdl.operation "llvm.func" {"sym_name" = %free, "function_type" = %func_type_attr_free, "linkage" = %linkage}
      %free_with_region = pdl.apply_native_rewrite "add_region"(%free_decl : !pdl.operation) : !pdl.operation
      pdl.erase %free_decl

      %create_region = pdl.attribute = "CreateLocalRegion"
      %func_type_attr_create_region = pdl.attribute = !llvm.func<ptr ()>
      %create_region_decl = pdl.operation "llvm.func" {"sym_name" = %create_region, "function_type" = %func_type_attr_create_region, "linkage" = %linkage}
      %create_region_with_region = pdl.apply_native_rewrite "add_region"(%create_region_decl : !pdl.operation) : !pdl.operation
      pdl.erase %create_region_decl

      %remove_region_exact = pdl.attribute = "RemoveLocalRegion"
      %func_type_attr_remove_region_exact = pdl.attribute = !llvm.func<void (ptr)>
      %remove_region_exact_decl = pdl.operation "llvm.func" {"sym_name" = %remove_region_exact, "function_type" = %func_type_attr_remove_region_exact, "linkage" = %linkage}
      %remove_region_exact_with_region = pdl.apply_native_rewrite "add_region"(%remove_region_exact_decl : !pdl.operation) : !pdl.operation
      pdl.erase %remove_region_exact_decl

      %init_region_cell = pdl.attribute = "InitRegionCell"
      %init_region_cell_type = pdl.attribute = !llvm.func<void (ptr, ptr)>
      %init_region_cell_decl = pdl.operation "llvm.func" {"sym_name" = %init_region_cell, "function_type" = %init_region_cell_type, "linkage" = %linkage}
      %init_region_cell_with_region = pdl.apply_native_rewrite "add_region"(%init_region_cell_decl : !pdl.operation) : !pdl.operation
      pdl.erase %init_region_cell_decl

      %project_name = pdl.attribute = "ProjectStored"
      %project_type = pdl.attribute = !llvm.func<void (ptr, ptr, ptr, ptr)>
      %project_decl = pdl.operation "llvm.func" {"sym_name" = %project_name, "function_type" = %project_type, "linkage" = %linkage}
      %project_body = pdl.apply_native_rewrite "add_region"(%project_decl : !pdl.operation) : !pdl.operation
      pdl.erase %project_decl
      %init_projection_name = pdl.attribute = "InitProjection"
      %init_projection_type = pdl.attribute = !llvm.func<void (ptr, ptr, ptr, i64)>
      %init_projection_decl = pdl.operation "llvm.func" {"sym_name" = %init_projection_name, "function_type" = %init_projection_type, "linkage" = %linkage}
      %init_projection_body = pdl.apply_native_rewrite "add_region"(%init_projection_decl : !pdl.operation) : !pdl.operation
      pdl.erase %init_projection_decl
      %bind_projected_name = pdl.attribute = "BindProjected"
      %bind_projected_type = pdl.attribute = !llvm.func<void (ptr, i32, ptr)>
      %bind_projected_decl = pdl.operation "llvm.func" {"sym_name" = %bind_projected_name, "function_type" = %bind_projected_type, "linkage" = %linkage}
      %bind_projected_body = pdl.apply_native_rewrite "add_region"(%bind_projected_decl : !pdl.operation) : !pdl.operation
      pdl.erase %bind_projected_decl
      %leaf_name = pdl.attribute = "ProjectLeaf"
      %leaf_decl = pdl.operation "llvm.func" {"sym_name" = %leaf_name, "function_type" = %project_type, "linkage" = %linkage}
      %leaf_body = pdl.apply_native_rewrite "add_region"(%leaf_decl : !pdl.operation) : !pdl.operation
      pdl.erase %leaf_decl

      %allocate = pdl.attribute = "Allocate"
      %func_type_attr_allocate = pdl.attribute = !llvm.func<ptr (ptr, i64)>
      %allocate_decl = pdl.operation "llvm.func" {"sym_name" = %allocate, "function_type" = %func_type_attr_allocate, "linkage" = %linkage}
      %allocate_with_region = pdl.apply_native_rewrite "add_region"(%allocate_decl : !pdl.operation) : !pdl.operation
      pdl.erase %allocate_decl

      %region_id = pdl.attribute = "RegionId"
      %func_type_attr_region_id = pdl.attribute = !llvm.func<i32 (ptr)>
      %region_id_decl = pdl.operation "llvm.func" {"sym_name" = %region_id, "function_type" = %func_type_attr_region_id, "linkage" = %linkage}
      %region_id_with_region = pdl.apply_native_rewrite "add_region"(%region_id_decl : !pdl.operation) : !pdl.operation
      pdl.erase %region_id_decl

      %region_of = pdl.attribute = "RegionOf"
      %func_type_attr_region_of = pdl.attribute = !llvm.func<ptr (ptr)>
      %region_of_decl = pdl.operation "llvm.func" {"sym_name" = %region_of, "function_type" = %func_type_attr_region_of, "linkage" = %linkage}
      %region_of_with_region = pdl.apply_native_rewrite "add_region"(%region_of_decl : !pdl.operation) : !pdl.operation
      pdl.erase %region_of_decl

      %set_output_region_frame = pdl.attribute = "SetOutputRegionFrame"
      %input_group_name = pdl.attribute = "InputRegionGroup"
      %input_group_type = pdl.attribute = !llvm.func<ptr (i32)>
      %input_group_decl = pdl.operation "llvm.func" {"sym_name" = %input_group_name, "function_type" = %input_group_type, "linkage" = %linkage}
      %input_group_region = pdl.apply_native_rewrite "add_region"(%input_group_decl : !pdl.operation) : !pdl.operation
      pdl.erase %input_group_decl

      %input_cell_name = pdl.attribute = "InputRegionCell"
      %input_cell_type = pdl.attribute = !llvm.func<ptr (ptr, i64, ptr)>
      %input_cell_decl = pdl.operation "llvm.func" {"sym_name" = %input_cell_name, "function_type" = %input_cell_type, "linkage" = %linkage}
      %input_cell_region = pdl.apply_native_rewrite "add_region"(%input_cell_decl : !pdl.operation) : !pdl.operation
      pdl.erase %input_cell_decl

      %fill_cells_name = pdl.attribute = "FillRegionCells"
      %fill_cells_type = pdl.attribute = !llvm.func<void (ptr, ptr, i64)>
      %fill_cells_decl = pdl.operation "llvm.func" {"sym_name" = %fill_cells_name, "function_type" = %fill_cells_type, "linkage" = %linkage}
      %fill_cells_region = pdl.apply_native_rewrite "add_region"(%fill_cells_decl : !pdl.operation) : !pdl.operation
      pdl.erase %fill_cells_decl

      %copy_cells_name = pdl.attribute = "CopyRegionCells"
      %copy_cells_type = pdl.attribute = !llvm.func<void (ptr, ptr, i64)>
      %copy_cells_decl = pdl.operation "llvm.func" {"sym_name" = %copy_cells_name, "function_type" = %copy_cells_type, "linkage" = %linkage}
      %copy_cells_region = pdl.apply_native_rewrite "add_region"(%copy_cells_decl : !pdl.operation) : !pdl.operation
      pdl.erase %copy_cells_decl

      %copy_buffer_name = pdl.attribute = "copy_buffer"
      %copy_buffer_type = pdl.attribute = !llvm.func<void (ptr, ptr, i64, i64)>
      %copy_buffer_decl = pdl.operation "llvm.func" {"sym_name" = %copy_buffer_name, "function_type" = %copy_buffer_type, "linkage" = %linkage}
      %copy_buffer_region = pdl.apply_native_rewrite "add_region"(%copy_buffer_decl : !pdl.operation) : !pdl.operation
      pdl.erase %copy_buffer_decl

      %freeze_group_name = pdl.attribute = "FreezeRegionGroup"
      %freeze_group_type = pdl.attribute = !llvm.func<ptr (ptr, ptr, i64)>
      %freeze_group_decl = pdl.operation "llvm.func" {"sym_name" = %freeze_group_name, "function_type" = %freeze_group_type, "linkage" = %linkage}
      %freeze_group_region = pdl.apply_native_rewrite "add_region"(%freeze_group_decl : !pdl.operation) : !pdl.operation
      pdl.erase %freeze_group_decl

      %frame_name = pdl.attribute = "output_region_frame"
      %frame_global_type = pdl.attribute = !llvm.ptr
      %frame_unit = pdl.attribute = unit
      %frame_address_space = pdl.attribute = 0 : i32
      %frame_global = pdl.operation "llvm.mlir.global" {"sym_name" = %frame_name, "global_type" = %frame_global_type, "linkage" = %linkage, "thread_local_" = %frame_unit, "addr_space" = %frame_address_space}
      %frame_global_region = pdl.apply_native_rewrite "add_region"(%frame_global : !pdl.operation) : !pdl.operation
      pdl.erase %frame_global
      %empty_frame_name = pdl.attribute = "empty_region_frame"
      %empty_frame_type = pdl.attribute = !llvm.array<3 x ptr>
      %empty_frame_global = pdl.operation "llvm.mlir.global" {"sym_name" = %empty_frame_name, "global_type" = %empty_frame_type, "constant" = %frame_unit, "linkage" = %linkage, "addr_space" = %frame_address_space}
      %empty_frame_region = pdl.apply_native_rewrite "add_region"(%empty_frame_global : !pdl.operation) : !pdl.operation
      pdl.erase %empty_frame_global

      %func_type_attr_set_output_region_frame = pdl.attribute = !llvm.func<ptr (ptr)>
      %set_output_region_frame_decl = pdl.operation "llvm.func" {"sym_name" = %set_output_region_frame, "function_type" = %func_type_attr_set_output_region_frame, "linkage" = %linkage}
      %set_output_region_frame_with_region = pdl.apply_native_rewrite "add_region"(%set_output_region_frame_decl : !pdl.operation) : !pdl.operation
      pdl.erase %set_output_region_frame_decl

      %restore_output_region_frame = pdl.attribute = "RestoreOutputRegionFrame"
      %func_type_attr_restore_output_region_frame = pdl.attribute = !llvm.func<void (ptr)>
      %restore_output_region_frame_decl = pdl.operation "llvm.func" {"sym_name" = %restore_output_region_frame, "function_type" = %func_type_attr_restore_output_region_frame, "linkage" = %linkage}
      %restore_output_region_frame_with_region = pdl.apply_native_rewrite "add_region"(%restore_output_region_frame_decl : !pdl.operation) : !pdl.operation
      pdl.erase %restore_output_region_frame_decl

      %output_region = pdl.attribute = "OutputRegion"
      %func_type_attr_output_region = pdl.attribute = !llvm.func<ptr (i32)>
      %output_region_decl = pdl.operation "llvm.func" {"sym_name" = %output_region, "function_type" = %func_type_attr_output_region, "linkage" = %linkage}
      %output_region_with_region = pdl.apply_native_rewrite "add_region"(%output_region_decl : !pdl.operation) : !pdl.operation
      pdl.erase %output_region_decl

      %output_region_slot = pdl.attribute = "OutputRegionSlot"
      %output_region_slot_decl = pdl.operation "llvm.func" {"sym_name" = %output_region_slot, "function_type" = %func_type_attr_output_region, "linkage" = %linkage}
      %output_region_slot_with_region = pdl.apply_native_rewrite "add_region"(%output_region_slot_decl : !pdl.operation) : !pdl.operation
      pdl.erase %output_region_slot_decl

      %materialize_region = pdl.attribute = "MaterializeRegion"
      %func_type_attr_materialize_region = pdl.attribute = !llvm.func<ptr (ptr, ptr)>
      %materialize_region_decl = pdl.operation "llvm.func" {"sym_name" = %materialize_region, "function_type" = %func_type_attr_materialize_region, "linkage" = %linkage}
      %materialize_region_with_region = pdl.apply_native_rewrite "add_region"(%materialize_region_decl : !pdl.operation) : !pdl.operation
      pdl.erase %materialize_region_decl
      
      %landing_pad = pdl.attribute = "setup_landing_pad"
      %func_type_attr1 = pdl.attribute = !llvm.func<void (i32, !llvm.ptr)>
      %setup_landing_pad_decl = pdl.operation "llvm.func" {"sym_name" = %landing_pad, "function_type" = %func_type_attr1, "linkage" = %linkage}
      %setup_landing_pad_with_region = pdl.apply_native_rewrite "add_region"(%setup_landing_pad_decl : !pdl.operation) : !pdl.operation
      pdl.erase %setup_landing_pad_decl
      
      %anoint = pdl.attribute = "anoint_trampoline"
      %func_type_attr2 = pdl.attribute = !llvm.func<void (ptr)>
      %anoint_trampoline_decl = pdl.operation "llvm.func" {"sym_name" = %anoint, "function_type" = %func_type_attr2, "linkage" = %linkage}
      %anoint_trampoline_with_region = pdl.apply_native_rewrite "add_region"(%anoint_trampoline_decl : !pdl.operation) : !pdl.operation
      pdl.erase %anoint_trampoline_decl

      %adjust_tramp = pdl.attribute = "adjust_trampoline"
      %func_type_attr22 = pdl.attribute = !llvm.func<ptr (ptr)>
      %adjust_tramp_decl = pdl.operation "llvm.func" {"sym_name" = %adjust_tramp, "function_type" = %func_type_attr22, "linkage" = %linkage}
      %adjust_tramp_with_region = pdl.apply_native_rewrite "add_region"(%adjust_tramp_decl : !pdl.operation) : !pdl.operation
      pdl.erase %adjust_tramp_decl
      
      %coro_init = pdl.attribute = "coroutine_init"
      %func_type_attr3 = pdl.attribute = !llvm.func<void (ptr, ptr, ptr, ptr, ptr, ptr)>
      %coroutine_init_decl = pdl.operation "llvm.func" {"sym_name" = %coro_init, "function_type" = %func_type_attr3, "linkage" = %linkage}
      %coroutine_init_with_region = pdl.apply_native_rewrite "add_region"(%coroutine_init_decl : !pdl.operation) : !pdl.operation
      pdl.erase %coroutine_init_decl
      
      %yield = pdl.attribute = "coroutine_yield"
      %func_type_attr6 = pdl.attribute = !llvm.func<void ()>
      %coroutine_yield_decl = pdl.operation "llvm.func" {"sym_name" = %yield, "function_type" = %func_type_attr6, "linkage" = %linkage}
      %coroutine_yield_with_region = pdl.apply_native_rewrite "add_region"(%coroutine_yield_decl : !pdl.operation) : !pdl.operation
      pdl.erase %coroutine_yield_decl

      %yield_cold = pdl.attribute = "coroutine_yield_cold"
      %yield_cold_decl = pdl.operation "llvm.func" {"sym_name" = %yield_cold, "function_type" = %func_type_attr6, "linkage" = %linkage}
      %yield_cold_with_region = pdl.apply_native_rewrite "add_region"(%yield_cold_decl : !pdl.operation) : !pdl.operation
      pdl.erase %yield_cold_decl

      %gcc = pdl.attribute = "get_current_coroutine"
      %func_type_attr7 = pdl.attribute = !llvm.func<ptr  ()>
      %get_current_coroutine_decl = pdl.operation "llvm.func" {"sym_name" = %gcc, "function_type" = %func_type_attr7, "linkage" = %linkage}
      %get_current_coroutine_with_region = pdl.apply_native_rewrite "add_region"(%get_current_coroutine_decl : !pdl.operation) : !pdl.operation
      pdl.erase %get_current_coroutine_decl
      
      %get_offset = pdl.attribute = "get_offset"
      %func_type_attr8 = pdl.attribute = !llvm.func<i32 (ptr, ptr)>
      %get_offset_decl = pdl.operation "llvm.func" {"sym_name" = %get_offset, "function_type" = %func_type_attr8, "linkage" = %linkage}
      %get_offset_with_region = pdl.apply_native_rewrite "add_region"(%get_offset_decl : !pdl.operation) : !pdl.operation
      pdl.erase %get_offset_decl
      %field_entry_name = pdl.attribute = "field_entry"
      %field_entry_type = pdl.attribute = !llvm.func<ptr (ptr, ptr, i64)>
      %field_entry_decl = pdl.operation "llvm.func" {"sym_name" = %field_entry_name, "function_type" = %field_entry_type, "linkage" = %linkage}
      %field_entry = pdl.apply_native_rewrite "add_region"(%field_entry_decl : !pdl.operation) : !pdl.operation
      pdl.erase %field_entry_decl

      %assume_offset = pdl.attribute = "assume_offset"
      %func_type_attr81 = pdl.attribute = !llvm.func<void (ptr, ptr)>
      %assume_offset_decl = pdl.operation "llvm.func" {"sym_name" = %assume_offset, "function_type" = %func_type_attr81, "linkage" = %linkage}
      %assume_offset_with_region = pdl.apply_native_rewrite "add_region"(%assume_offset_decl : !pdl.operation) : !pdl.operation
      pdl.erase %assume_offset_decl

      %box = pdl.attribute = "_box_Default"
      %func_type_attr9 = pdl.attribute = !llvm.func<!llvm.struct<(ptr, i192)> (ptr, ptr)>
      %box_decl = pdl.operation "llvm.func" {"sym_name" = %box, "function_type" = %func_type_attr9, "linkage" = %linkage}
      %box_with_region = pdl.apply_native_rewrite "add_region"(%box_decl : !pdl.operation) : !pdl.operation
      pdl.erase %box_decl

      %unbox = pdl.attribute = "_unbox_Default"
      %func_type_attr99 = pdl.attribute = !llvm.func<!llvm.void (!llvm.struct<(ptr, i192)>, ptr, ptr)>
      %unbox_decl = pdl.operation "llvm.func" {"sym_name" = %unbox, "function_type" = %func_type_attr99, "linkage" = %linkage}
      %unbox_with_region = pdl.apply_native_rewrite "add_region"(%unbox_decl : !pdl.operation) : !pdl.operation
      pdl.erase %unbox_decl

      %size = pdl.attribute = "_size_Default"
      %func_type_attr777 = pdl.attribute = !llvm.func<!llvm.struct<(i64, i64)> (ptr)>
      %size_decl = pdl.operation "llvm.func" {"sym_name" = %size, "function_type" = %func_type_attr777, "linkage" = %linkage}
      %size_with_region = pdl.apply_native_rewrite "add_region"(%size_decl : !pdl.operation) : !pdl.operation
      pdl.erase %size_decl

      %unbox_union = pdl.attribute = "_unbox_union_typ"
      %unbox_union_decl = pdl.operation "llvm.func" {"sym_name" = %unbox_union, "function_type" = %func_type_attr99, "linkage" = %linkage}
      %unbox_union_with_region = pdl.apply_native_rewrite "add_region"(%unbox_union_decl : !pdl.operation) : !pdl.operation
      pdl.erase %unbox_union_decl

      %tuple_data_size = pdl.attribute = "_data_size_tuple_typ"
      %func_type_attr95 = pdl.attribute = !llvm.func<!llvm.struct<(i64, i64)> (ptr)>
      %tuple_data_size_decl = pdl.operation "llvm.func" {"sym_name" = %tuple_data_size, "function_type" = %func_type_attr95, "linkage" = %linkage}
      %tuple_data_size_with_region = pdl.apply_native_rewrite "add_region"(%tuple_data_size_decl : !pdl.operation) : !pdl.operation
      pdl.erase %tuple_data_size_decl

      %union_data_size = pdl.attribute = "_data_size_union_typ"
      %func_type_attr96 = pdl.attribute = !llvm.func<!llvm.struct<(i64, i64)> (ptr)>
      %union_data_size_decl = pdl.operation "llvm.func" {"sym_name" = %union_data_size, "function_type" = %func_type_attr96, "linkage" = %linkage}
      %union_data_size_with_region = pdl.apply_native_rewrite "add_region"(%union_data_size_decl : !pdl.operation) : !pdl.operation
      pdl.erase %union_data_size_decl
      
      %subtype = pdl.attribute = "subtype_test"
      %func_type_attr10 = pdl.attribute = !llvm.func<i1 (i64, i64, i64, i64, ptr)>
      %subtype_test_decl = pdl.operation "llvm.func" {"sym_name" = %subtype, "function_type" = %func_type_attr10, "linkage" = %linkage}
      %subtype_test_with_region = pdl.apply_native_rewrite "add_region"(%subtype_test_decl : !pdl.operation) : !pdl.operation
      pdl.erase %subtype_test_decl

      %type_match = pdl.attribute = "type_match"
      %type_match_sig = pdl.attribute = !llvm.func<i1 (ptr, ptr, i1)>
      %type_match_decl = pdl.operation "llvm.func" {"sym_name" = %type_match, "function_type" = %type_match_sig, "linkage" = %linkage}
      %type_match_body = pdl.apply_native_rewrite "add_region"(%type_match_decl : !pdl.operation) : !pdl.operation
      pdl.erase %type_match_decl
      %type_leaf = pdl.attribute = "type_leaf"
      %type_leaf_sig = pdl.attribute = !llvm.func<i32 (ptr, ptr, i1, i1)>
      %type_leaf_decl = pdl.operation "llvm.func" {"sym_name" = %type_leaf, "function_type" = %type_leaf_sig, "linkage" = %linkage}
      %type_leaf_body = pdl.apply_native_rewrite "add_region"(%type_leaf_decl : !pdl.operation) : !pdl.operation
      pdl.erase %type_leaf_decl
      %type_union = pdl.attribute = "type_union"
      %type_union_decl = pdl.operation "llvm.func" {"sym_name" = %type_union, "function_type" = %type_leaf_sig, "linkage" = %linkage}
      %type_union_body = pdl.apply_native_rewrite "add_region"(%type_union_decl : !pdl.operation) : !pdl.operation
      pdl.erase %type_union_decl
      %type_value = pdl.attribute = "type_value"
      %type_value_sig = pdl.attribute = !llvm.func<i1 (ptr, ptr)>
      %type_value_decl = pdl.operation "llvm.func" {"sym_name" = %type_value, "function_type" = %type_value_sig, "linkage" = %linkage}
      %type_value_body = pdl.apply_native_rewrite "add_region"(%type_value_decl : !pdl.operation) : !pdl.operation
      pdl.erase %type_value_decl
      %type_rank = pdl.attribute = "type_rank"
      %type_rank_sig = pdl.attribute = !llvm.func<i32 (ptr, ptr, ptr, ptr)>
      %type_rank_decl = pdl.operation "llvm.func" {"sym_name" = %type_rank, "function_type" = %type_rank_sig, "linkage" = %linkage}
      %type_rank_body = pdl.apply_native_rewrite "add_region"(%type_rank_decl : !pdl.operation) : !pdl.operation
      pdl.erase %type_rank_decl
      
      %subtype_wrapper = pdl.attribute = "subtype_test_wrapper"
      %func_type_attr11 = pdl.attribute = !llvm.func<i1 (ptr, i64, i64, i64, i64, ptr)>
      %subtype_test_wrapper_decl = pdl.operation "llvm.func" {"sym_name" = %subtype_wrapper, "function_type" = %func_type_attr11, "linkage" = %linkage}
      %subtype_test_wrapper_with_region = pdl.apply_native_rewrite "add_region"(%subtype_test_wrapper_decl : !pdl.operation) : !pdl.operation
      pdl.erase %subtype_test_wrapper_decl

      %size_wrapper = pdl.attribute = "size_wrapper"
      %func_type_attr5153 = pdl.attribute = !llvm.func<!llvm.struct<(i64, i64)> (ptr, ptr)>
      %size_wrapper_decl = pdl.operation "llvm.func" {"sym_name" = %size_wrapper, "function_type" = %func_type_attr5153, "linkage" = %linkage}
      %size_wrapper_with_region = pdl.apply_native_rewrite "add_region"(%size_wrapper_decl : !pdl.operation) : !pdl.operation
      pdl.erase %size_wrapper_decl

      %typegetter = pdl.attribute = "typegetter_wrapper"
      %func_type_attr5154 = pdl.attribute = !llvm.func<ptr (ptr, ptr)>
      %typegetter_decl = pdl.operation "llvm.func" {"sym_name" = %typegetter, "function_type" = %func_type_attr5154, "linkage" = %linkage}
      %typegetter_with_region = pdl.apply_native_rewrite "add_region"(%typegetter_decl : !pdl.operation) : !pdl.operation
      pdl.erase %typegetter_decl

      %box_wrapper = pdl.attribute = "box_wrapper"
      %func_type_attr807 = pdl.attribute = !llvm.func<!llvm.struct<(ptr, i192)> (ptr, ptr, ptr)>
      %box_wrapper_decl = pdl.operation "llvm.func" {"sym_name" = %box_wrapper, "function_type" = %func_type_attr807, "linkage" = %linkage}
      %box_wrapper_with_region = pdl.apply_native_rewrite "add_region"(%box_wrapper_decl : !pdl.operation) : !pdl.operation
      pdl.erase %box_wrapper_decl

      %unbox_wrapper = pdl.attribute = "unbox_wrapper"
      %func_type_attr808 = pdl.attribute = !llvm.func<void (ptr, !llvm.struct<(ptr, i192)>, ptr, ptr)>
      %unbox_wrapper_decl = pdl.operation "llvm.func" {"sym_name" = %unbox_wrapper, "function_type" = %func_type_attr808, "linkage" = %linkage}
      %unbox_wrapper_with_region = pdl.apply_native_rewrite "add_region"(%unbox_wrapper_decl : !pdl.operation) : !pdl.operation
      pdl.erase %unbox_wrapper_decl

      %buffer_unbox = pdl.attribute = "buffer_unbox"
      %buffer_unbox_decl = pdl.operation "llvm.func" {"sym_name" = %buffer_unbox, "function_type" = %func_type_attr808, "linkage" = %linkage}
      %buffer_unbox_region = pdl.apply_native_rewrite "add_region"(%buffer_unbox_decl : !pdl.operation) : !pdl.operation
      pdl.erase %buffer_unbox_decl

      %field_load = pdl.attribute = "field_load"
      %field_load_type = pdl.attribute = !llvm.func<ptr (ptr)>
      %field_load_decl = pdl.operation "llvm.func" {"sym_name" = %field_load, "function_type" = %field_load_type, "linkage" = %linkage}
      %field_load_region = pdl.apply_native_rewrite "add_region"(%field_load_decl : !pdl.operation) : !pdl.operation
      pdl.erase %field_load_decl

      %behavior_wrapper = pdl.attribute = "behavior_wrapper"
      %func_type_attr834 = pdl.attribute = !llvm.func<ptr (ptr, !llvm.struct<(ptr, ptr, i64, i32, i32)>, ptr)>
      %behavior_wrapper_decl = pdl.operation "llvm.func" {"sym_name" = %behavior_wrapper, "function_type" = %func_type_attr834, "linkage" = %linkage}
      %behavior_wrapper_with_region = pdl.apply_native_rewrite "add_region"(%behavior_wrapper_decl : !pdl.operation) : !pdl.operation
      pdl.erase %behavior_wrapper_decl

      %class_behavior_wrapper = pdl.attribute = "class_behavior_wrapper"
      %func_type_attr2834 = pdl.attribute = !llvm.func<ptr (ptr, ptr)>
      %class_behavior_wrapper_decl = pdl.operation "llvm.func" {"sym_name" = %class_behavior_wrapper, "function_type" = %func_type_attr2834, "linkage" = %linkage}
      %class_behavior_wrapper_with_region = pdl.apply_native_rewrite "add_region"(%class_behavior_wrapper_decl : !pdl.operation) : !pdl.operation
      pdl.erase %class_behavior_wrapper_decl

      %coro_call = pdl.attribute = "coroutine_call"
      %func_type_attr12 = pdl.attribute = !llvm.func<i1 (ptr, ptr, i1)>
      %coroutine_call_decl = pdl.operation "llvm.func" {"sym_name" = %coro_call, "function_type" = %func_type_attr12, "linkage" = %linkage}
      %coroutine_call_with_region = pdl.apply_native_rewrite "add_region"(%coroutine_call_decl : !pdl.operation) : !pdl.operation
      pdl.erase %coroutine_call_decl
      
      pdl.erase %root
    }
  }
  pdl.pattern @LowerBufferGetParameterized : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %parameterization = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %elem_type = pdl.type
    %i64_type = pdl.type : i64
    %root = pdl.operation "mid.buffer_get"(%receiver, %index, %parameterization : !pdl.value, !pdl.value, !pdl.value) {"typ" = %elem_type_attr} -> (%elem_type : !pdl.type)
    pdl.rewrite %root {
      %size_align_tuple = pdl.type : !llvm.struct<(i64, i64)>
      %type_size_align = pdl.operation "mid.size"(%parameterization : !pdl.value) -> (%size_align_tuple : !pdl.type)
      %type_size_align_result = pdl.result 0 of %type_size_align
      %position = pdl.attribute = array<i64: 0>
      %type_size = pdl.operation "placeholder.extractvalue"(%type_size_align_result : !pdl.value) {"position" = %position} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size

      %indexation = pdl.operation "mid.buffer_indexation"(%receiver, %index, %type_size_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
      %indexation_result = pdl.result 0 of %indexation
      %box_type = pdl.type : !llvm.struct<(ptr, i192)>
      %box = pdl.operation "mid.box_call"(%indexation_result, %parameterization : !pdl.value, !pdl.value) -> (%box_type : !pdl.type)
      %box_result = pdl.result 0 of %box
      %wrap = pdl.operation "mid.wrap"(%box_result : !pdl.value)
      pdl.replace %root with %wrap
    }
  }
  pdl.pattern @LowerBufferGet : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %i32_type = pdl.type : i32
    %i64_type = pdl.type : i64
    %i8_attr = pdl.attribute = i8
    %root = pdl.operation "mid.buffer_get"(%receiver, %index : !pdl.value, !pdl.value) {"typ" = %elem_type_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %elem_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %type_size = pdl.operation "mid.type_size" {"typ" = %elem_type_attr} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size
      %indexation = pdl.operation "mid.buffer_indexation"(%receiver, %index, %type_size_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
      %indexation_result = pdl.result 0 of %indexation
      %alignment = pdl.attribute = 1 : i64
      %tbaa = pdl.attribute = [#buffer_tag]
      %assign = pdl.operation "mid.assign"(%alloca_result, %indexation_result : !pdl.value, !pdl.value) {"typ" = %elem_type_attr, "alignment" = %alignment, "tbaa" = %tbaa}
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerVecLoad : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %vec_type_attr = pdl.attribute
    %alignment = pdl.attribute
    %i64_type = pdl.type : i64
    %root = pdl.operation "mid.vec_load"(%receiver, %index : !pdl.value, !pdl.value) {"elem_typ" = %elem_type_attr, "vec_typ" = %vec_type_attr, "alignment" = %alignment} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %vec_type = pdl.apply_native_rewrite "type_attr_to_type"(%vec_type_attr : !pdl.attribute) : !pdl.type
      %alloca = pdl.operation "mid.alloc" {"typ" = %vec_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %type_size = pdl.operation "mid.type_size" {"typ" = %elem_type_attr} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size
      %indexation = pdl.operation "mid.buffer_indexation"(%receiver, %index, %type_size_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
      %indexation_result = pdl.result 0 of %indexation
      %load = pdl.operation "llvm.load"(%indexation_result: !pdl.value) {"alignment" = %alignment} -> (%vec_type : !pdl.type)
      %load_result = pdl.result 0 of %load
      %store = pdl.operation "llvm.store"(%load_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerVecStore : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %vals = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %vec_type_attr = pdl.attribute
    %alignment = pdl.attribute
    %i64_type = pdl.type : i64
    %root = pdl.operation "mid.vec_store"(%receiver, %index, %vals : !pdl.value, !pdl.value, !pdl.value) {"elem_typ" = %elem_type_attr, "vec_typ" = %vec_type_attr, "alignment" = %alignment}
    pdl.rewrite %root {
      %vec_type = pdl.apply_native_rewrite "type_attr_to_type"(%vec_type_attr : !pdl.attribute) : !pdl.type
      %type_size = pdl.operation "mid.type_size" {"typ" = %elem_type_attr} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size
      %indexation = pdl.operation "mid.buffer_indexation"(%receiver, %index, %type_size_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
      %indexation_result = pdl.result 0 of %indexation

      %load_vals = pdl.operation "llvm.load"(%vals : !pdl.value) -> (%vec_type : !pdl.type)
      %load_vals_result = pdl.result 0 of %load_vals

      %store = pdl.operation "llvm.store"(%load_vals_result, %indexation_result : !pdl.value, !pdl.value) {"alignment" = %alignment}
      pdl.replace %root with %store
    }
  }
  pdl.pattern @LowerGatherRamp : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %val_type_attr = pdl.attribute
    %vec_type_attr = pdl.attribute
    %refer_typ = pdl.attribute
    %tup_type_attr = pdl.attribute
    %ptrs_vec_attr = pdl.attribute
    %idx_typ_attr = pdl.attribute
    %mask_typ_attr = pdl.attribute
    %alignment = pdl.attribute
    %value = pdl.operand
    %lanes_attr = pdl.attribute
    %step_vec = pdl.attribute
    %ramp = pdl.operation "mid.ramp"(%value : !pdl.value) {"tup_typ" = %tup_type_attr, "lanes" = %lanes_attr, "val_typ" = %val_type_attr, "step_vec" = %step_vec} -> (%ptr_type : !pdl.type)
    %ramp_result = pdl.result 0 of %ramp
    %refer = pdl.operation "mid.refer"(%ramp_result : !pdl.value) {"typ" = %refer_typ} -> (%ptr_type : !pdl.type)
    %index = pdl.result 0 of %refer
    %root = pdl.operation "mid.gather"(%receiver, %index : !pdl.value, !pdl.value) {"elem_typ" = %elem_type_attr, "vec_typ" = %vec_type_attr, "ptrs_vec" = %ptrs_vec_attr, "idx_typ" = %idx_typ_attr, "mask_typ" = %mask_typ_attr, "alignment" = %alignment} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %val_type = pdl.apply_native_rewrite "type_attr_to_type"(%val_type_attr : !pdl.attribute) : !pdl.type
      %i64_type = pdl.type : i64
      %i64_type_attr = pdl.attribute = i64
      %load_val = pdl.operation "llvm.load"(%value : !pdl.value) -> (%val_type : !pdl.type)
      %load_result = pdl.result 0 of %load_val
      %new_index = pdl.operation "arith.extsi"(%load_result : !pdl.value) -> (%i64_type : !pdl.type)
      %new_index_result = pdl.result 0 of %new_index
      %wrapped = pdl.operation "mid.wrap"(%new_index_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %wrapped_result = pdl.result 0 of %wrapped
      %vec_load = pdl.operation "mid.vec_load"(%receiver, %wrapped_result : !pdl.value, !pdl.value) {"elem_typ" = %elem_type_attr, "vec_typ" = %vec_type_attr, "alignment" = %alignment} -> (%ptr_type : !pdl.type)
      pdl.replace %root with %vec_load
    }
  }
  pdl.pattern @LowerGather : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %vec_type_attr = pdl.attribute
    %ptrs_vec_attr = pdl.attribute
    %idx_typ_attr = pdl.attribute
    %mask_typ_attr = pdl.attribute
    %alignment = pdl.attribute
    %i1_type = pdl.type : i1
    %root = pdl.operation "mid.gather"(%receiver, %index : !pdl.value, !pdl.value) {"elem_typ" = %elem_type_attr, "vec_typ" = %vec_type_attr, "ptrs_vec" = %ptrs_vec_attr, "idx_typ" = %idx_typ_attr, "mask_typ" = %mask_typ_attr, "alignment" = %alignment} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %vec_typ = pdl.apply_native_rewrite "type_attr_to_type"(%vec_type_attr : !pdl.attribute) : !pdl.type
      %ptrs_vec = pdl.apply_native_rewrite "array_to_vector"(%ptrs_vec_attr : !pdl.attribute) : !pdl.type
      %idx_typ = pdl.apply_native_rewrite "type_attr_to_type"(%idx_typ_attr : !pdl.attribute) : !pdl.type
      %mask_typ = pdl.apply_native_rewrite "type_attr_to_type"(%mask_typ_attr : !pdl.attribute) : !pdl.type

      %alloca = pdl.operation "mid.alloc" {"typ" = %vec_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca

      %load_index = pdl.operation "llvm.load"(%index : !pdl.value) -> (%idx_typ : !pdl.type)
      %load_index_result = pdl.result 0 of %load_index

      %buf_ptr = pdl.operation "llvm.load"(%receiver : !pdl.value) -> (%ptr_type : !pdl.type)
      %buf_ptr_result = pdl.result 0 of %buf_ptr

      %indices = pdl.attribute = array<i32: -2147483648>
      %gep1 = pdl.operation "llvm.getelementptr"(%buf_ptr_result, %load_index_result : !pdl.value, !pdl.value) {"elem_type" = %elem_type_attr, "rawConstantIndices" = %indices} -> (%ptrs_vec : !pdl.type)
      %gep1_result = pdl.result 0 of %gep1

      %one_attr = pdl.attribute = 1
      %one = pdl.operation "llvm.mlir.constant" {"value" = %one_attr} -> (%i1_type : !pdl.type)
      %one_result = pdl.result 0 of %one
      %mask = pdl.operation "vector.broadcast"(%one_result : !pdl.value) -> (%mask_typ : !pdl.type)
      %mask_result = pdl.result 0 of %mask
      %passthru = pdl.operation "llvm.mlir.poison" -> (%vec_typ : !pdl.type)
      %passthru_result = pdl.result 0 of %passthru

      %gather = pdl.operation "llvm.intr.masked.gather"(%gep1_result, %mask_result, %passthru_result : !pdl.value, !pdl.value, !pdl.value) {"alignment" = %alignment} -> (%vec_typ : !pdl.type)
      %gather_result = pdl.result 0 of %gather
      
      %store = pdl.operation "llvm.store"(%gather_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerScatter : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %vals = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %vec_type_attr = pdl.attribute
    %ptrs_vec_attr = pdl.attribute
    %idx_typ_attr = pdl.attribute
    %mask_typ_attr = pdl.attribute
    %alignment = pdl.attribute
    %i1_type = pdl.type : i1
    %root = pdl.operation "mid.scatter"(%receiver, %index, %vals : !pdl.value, !pdl.value, !pdl.value) {"elem_typ" = %elem_type_attr, "vec_typ" = %vec_type_attr, "ptrs_vec" = %ptrs_vec_attr, "idx_typ" = %idx_typ_attr, "mask_typ" = %mask_typ_attr, "alignment" = %alignment}
    pdl.rewrite %root {
      %vec_typ = pdl.apply_native_rewrite "type_attr_to_type"(%vec_type_attr : !pdl.attribute) : !pdl.type
      %ptrs_vec = pdl.apply_native_rewrite "array_to_vector"(%ptrs_vec_attr : !pdl.attribute) : !pdl.type
      %idx_typ = pdl.apply_native_rewrite "type_attr_to_type"(%idx_typ_attr : !pdl.attribute) : !pdl.type
      %mask_typ = pdl.apply_native_rewrite "type_attr_to_type"(%mask_typ_attr : !pdl.attribute) : !pdl.type

      %load_index = pdl.operation "llvm.load"(%index : !pdl.value) -> (%idx_typ : !pdl.type)
      %load_index_result = pdl.result 0 of %load_index

      %load_vals = pdl.operation "llvm.load"(%vals : !pdl.value) -> (%vec_typ : !pdl.type)
      %load_vals_result = pdl.result 0 of %load_vals

      %buf_ptr = pdl.operation "llvm.load"(%receiver : !pdl.value) -> (%ptr_type : !pdl.type)
      %buf_ptr_result = pdl.result 0 of %buf_ptr

      %indices = pdl.attribute = array<i32: -2147483648>
      %gep1 = pdl.operation "llvm.getelementptr"(%buf_ptr_result, %load_index_result : !pdl.value, !pdl.value) {"elem_type" = %elem_type_attr, "rawConstantIndices" = %indices} -> (%ptrs_vec : !pdl.type)
      %gep1_result = pdl.result 0 of %gep1

      %one_attr = pdl.attribute = 1
      %one = pdl.operation "llvm.mlir.constant" {"value" = %one_attr} -> (%i1_type : !pdl.type)
      %one_result = pdl.result 0 of %one
      %mask = pdl.operation "vector.broadcast"(%one_result : !pdl.value) -> (%mask_typ : !pdl.type)
      %mask_result = pdl.result 0 of %mask

      %scatter = pdl.operation "llvm.intr.masked.scatter"(%load_vals_result, %gep1_result, %mask_result : !pdl.value, !pdl.value, !pdl.value) {"alignment" = %alignment}
      
      pdl.replace %root with %scatter
    }
  }
  pdl.pattern @LowerBufferSetParameterized : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %value_ptr = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %parameterization = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %i64_type = pdl.type : i64
    %root = pdl.operation "mid.buffer_set"(%receiver, %index, %value_ptr, %parameterization : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"typ" = %elem_type_attr}
    pdl.rewrite %root {
      %size_align_tuple = pdl.type : !llvm.struct<(i64, i64)>
      %type_size_align = pdl.operation "mid.size"(%parameterization : !pdl.value) -> (%size_align_tuple : !pdl.type)
      %type_size_align_result = pdl.result 0 of %type_size_align
      %position = pdl.attribute = array<i64: 0>
      %type_size = pdl.operation "placeholder.extractvalue"(%type_size_align_result : !pdl.value) {"position" = %position} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size

      %indexation = pdl.operation "mid.buffer_indexation"(%receiver, %index, %type_size_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
      %indexation_result = pdl.result 0 of %indexation
      %box_type = pdl.type : !llvm.struct<(ptr, i192)>
      %unwrap = pdl.operation "mid.unwrap"(%value_ptr : !pdl.value) -> (%box_type : !pdl.type)
      %unwrap_result = pdl.result 0 of %unwrap
      %unbox = pdl.operation "mid.unbox_call"(%unwrap_result, %parameterization, %indexation_result : !pdl.value, !pdl.value, !pdl.value)
      pdl.replace %root with %unbox
    }
  }
  pdl.pattern @LowerBufferSet : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %receiver = pdl.operand : %ptr_type
    %value_ptr = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %elem_type_attr = pdl.attribute
    %i64_type = pdl.type : i64
    %root = pdl.operation "mid.buffer_set"(%receiver, %index, %value_ptr : !pdl.value, !pdl.value, !pdl.value) {"typ" = %elem_type_attr}
    pdl.rewrite %root {
      %elem_type = pdl.apply_native_rewrite "type_attr_to_type"(%elem_type_attr : !pdl.attribute) : !pdl.type
      %type_size = pdl.operation "mid.type_size" {"typ" = %elem_type_attr} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size
      %indexation = pdl.operation "mid.buffer_indexation"(%receiver, %index, %type_size_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
      %indexation_result = pdl.result 0 of %indexation
      %tbaa = pdl.attribute = [#buffer_tag]
      %alignment = pdl.attribute = 1 : i64
      %assign = pdl.operation "mid.assign"(%indexation_result, %value_ptr : !pdl.value, !pdl.value) {"typ" = %elem_type_attr, "tbaa" = %tbaa, "alignment" = %alignment}
      pdl.replace %root with %assign
    }
  }
  pdl.pattern @LowerBufferCopyRange : benefit(1) {
    %destination = pdl.operand
    %source = pdl.operand
    %source_index = pdl.operand
    %destination_index = pdl.operand
    %count = pdl.operand
    %parameterization = pdl.operands
    %typ = pdl.attribute
    %root = pdl.operation "mid.buffer_copy_range"(%destination, %source, %source_index, %destination_index, %count, %parameterization : !pdl.value, !pdl.value, !pdl.value, !pdl.value, !pdl.value, !pdl.range<value>) {"typ" = %typ}
    pdl.rewrite %root {
      %i64 = pdl.type : i64
      %ptr = pdl.type : !llvm.ptr
      %width = pdl.operation "mid.type_size"(%parameterization : !pdl.range<value>) {"typ" = %typ} -> (%i64 : !pdl.type)
      %width_result = pdl.result 0 of %width
      %from = pdl.operation "mid.buffer_indexation"(%source, %source_index, %width_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      %from_result = pdl.result 0 of %from
      %to = pdl.operation "mid.buffer_indexation"(%destination, %destination_index, %width_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      %to_result = pdl.result 0 of %to
      %length = pdl.operation "llvm.load"(%count : !pdl.value) -> (%i64 : !pdl.type)
      %length_result = pdl.result 0 of %length
      %callee = pdl.attribute = @copy_buffer
      %segments = pdl.attribute = array<i32: 4, 0>
      %bundles = pdl.attribute = array<i32>
      %copy = pdl.operation "placeholder.call"(%to_result, %from_result, %length_result, %width_result : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles}
      pdl.replace %root with %copy
    }
  }
  pdl.pattern @LowerBufferCopy : benefit(1) {
    %source = pdl.operand
    %destination = pdl.operand
    %size = pdl.operand
    %root = pdl.operation "mid.buffer_copy"(%source, %destination, %size : !pdl.value, !pdl.value, !pdl.value)
    pdl.rewrite %root {
      %volatile = pdl.attribute = false
      %tbaa = pdl.attribute = [#buffer_tag]
      %copy = pdl.operation "llvm.intr.memmove"(%destination, %source, %size : !pdl.value, !pdl.value, !pdl.value) {"isVolatile" = %volatile, "tbaa" = %tbaa}
      pdl.replace %root with %copy
    }
  }
  pdl.pattern @LowerBufferIndexation : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %i32_type = pdl.type : i32
    %i64_type = pdl.type : i64
    %i8_attr = pdl.attribute = i8
    %receiver = pdl.operand : %ptr_type
    %index = pdl.operand : %ptr_type
    %type_size = pdl.operand : %i64_type
    %root = pdl.operation "mid.buffer_indexation"(%receiver, %index, %type_size : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %buf_ptr = pdl.operation "llvm.load"(%receiver : !pdl.value) -> (%ptr_type : !pdl.type)
      %buf_ptr_result = pdl.result 0 of %buf_ptr
      %idx = pdl.operation "llvm.load"(%index : !pdl.value) -> (%i64_type : !pdl.type)
      %idx_result = pdl.result 0 of %idx
      %idx_bytes = pdl.operation "arith.muli"(%type_size, %idx_result : !pdl.value, !pdl.value) -> (%i64_type : !pdl.type)
      %idx_bytes_result = pdl.result 0 of %idx_bytes
      %indices = pdl.attribute = array<i32: -2147483648>
      %gep1 = pdl.operation "llvm.getelementptr"(%buf_ptr_result, %idx_bytes_result : !pdl.value, !pdl.value) {"elem_type" = %i8_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep1_result = pdl.result 0 of %gep1
      pdl.replace %root with (%gep1_result : !pdl.value)
    }
  }
  pdl.pattern @LowerCreateBufferParameterized : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %i64_type = pdl.type : i64
    %size = pdl.operand : %ptr_type
    %parameterization = pdl.operand : %ptr_type
    %typ_attr = pdl.attribute
    %region = pdl.attribute
    %segments = pdl.attribute = array<i32: 1, 1, 0>
    %root = pdl.operation "mid.create_buffer"(%size, %parameterization : !pdl.value, !pdl.value) {"typ" = %typ_attr, "region_id" = %region, "operandSegmentSizes" = %segments} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %size_align_tuple = pdl.type : !llvm.struct<(i64, i64)>
      %type_size_align = pdl.operation "mid.size"(%parameterization : !pdl.value) -> (%size_align_tuple : !pdl.type)
      %type_size_align_result = pdl.result 0 of %type_size_align
      %position = pdl.attribute = array<i64: 0>
      %type_size = pdl.operation "placeholder.extractvalue"(%type_size_align_result : !pdl.value) {"position" = %position} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size

      %dynamic = pdl.operation "mid.create_buffer_dynamic"(%size, %type_size_result : !pdl.value, !pdl.value) {"region_id" = %region} -> (%ptr_type : !pdl.type)
      pdl.replace %root with %dynamic
    }
  }
  pdl.pattern @LowerCreateBufferParameterizedRegion : benefit(3) {
    %ptr_type = pdl.type : !llvm.ptr
    %i64_type = pdl.type : i64
    %size = pdl.operand : %ptr_type
    %parameterization = pdl.operand : %ptr_type
    %region_arg = pdl.operand : %ptr_type
    %typ_attr = pdl.attribute
    %region = pdl.attribute
    %segments = pdl.attribute = array<i32: 1, 1, 1>
    %root = pdl.operation "mid.create_buffer"(%size, %parameterization, %region_arg : !pdl.value, !pdl.value, !pdl.value) {"typ" = %typ_attr, "region_id" = %region, "operandSegmentSizes" = %segments} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %size_align_tuple = pdl.type : !llvm.struct<(i64, i64)>
      %type_size_align = pdl.operation "mid.size"(%parameterization : !pdl.value) -> (%size_align_tuple : !pdl.type)
      %type_size_align_result = pdl.result 0 of %type_size_align
      %position = pdl.attribute = array<i64: 0>
      %type_size = pdl.operation "placeholder.extractvalue"(%type_size_align_result : !pdl.value) {"position" = %position} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size

      %dynamic = pdl.operation "mid.create_buffer_dynamic"(%size, %type_size_result, %region_arg : !pdl.value, !pdl.value, !pdl.value) {"region_id" = %region} -> (%ptr_type : !pdl.type)
      pdl.replace %root with %dynamic
    }
  }
  pdl.pattern @LowerCreateBufferStatic : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %i64_type = pdl.type : i64
    %size = pdl.operand : %ptr_type
    %typ_attr = pdl.attribute
    %region = pdl.attribute
    %segments = pdl.attribute = array<i32: 1, 0, 0>
    %root = pdl.operation "mid.create_buffer"(%size : !pdl.value) {"typ" = %typ_attr, "region_id" = %region, "operandSegmentSizes" = %segments} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %type_size = pdl.operation "mid.type_size" {"typ" = %typ_attr} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size
      %dynamic = pdl.operation "mid.create_buffer_dynamic"(%size, %type_size_result : !pdl.value, !pdl.value) {"region_id" = %region} -> (%ptr_type : !pdl.type)
      pdl.replace %root with %dynamic
    }
  }
  pdl.pattern @LowerCreateBufferStaticRegion : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %i64_type = pdl.type : i64
    %size = pdl.operand : %ptr_type
    %region_arg = pdl.operand : %ptr_type
    %typ_attr = pdl.attribute
    %region = pdl.attribute
    %segments = pdl.attribute = array<i32: 1, 0, 1>
    %root = pdl.operation "mid.create_buffer"(%size, %region_arg : !pdl.value, !pdl.value) {"typ" = %typ_attr, "region_id" = %region, "operandSegmentSizes" = %segments} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %type_size = pdl.operation "mid.type_size" {"typ" = %typ_attr} -> (%i64_type : !pdl.type)
      %type_size_result = pdl.result 0 of %type_size
      %dynamic = pdl.operation "mid.create_buffer_dynamic"(%size, %type_size_result, %region_arg : !pdl.value, !pdl.value, !pdl.value) {"region_id" = %region} -> (%ptr_type : !pdl.type)
      pdl.replace %root with %dynamic
    }
  }
  pdl.pattern @LowerCreateBufferDynamic : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %i64_type = pdl.type : i64
    %size = pdl.operand : %ptr_type
    %type_size = pdl.operand : %i64_type
    %region = pdl.attribute
    %root = pdl.operation "mid.create_buffer_dynamic"(%size, %type_size : !pdl.value, !pdl.value) {"region_id" = %region} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %null_op = pdl.operation "llvm.mlir.zero" -> (%ptr_type : !pdl.type)
      %null = pdl.result 0 of %null_op
      %dynamic = pdl.operation "mid.create_buffer_dynamic"(%size, %type_size, %null : !pdl.value, !pdl.value, !pdl.value) {"region_id" = %region} -> (%ptr_type : !pdl.type)
      pdl.replace %root with %dynamic
    }
  }
  pdl.pattern @LowerCreateRegion : benefit(1) {
    %reg_name = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.create_region" {"reg_name" = %reg_name} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @CreateLocalRegion
      %opsegsize = pdl.attribute = array<i32: 0, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call" {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%ptr_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerRemoveRegion : benefit(1) {
    %reg_name = pdl.attribute
    %region = pdl.operand
    %root = pdl.operation "mid.remove_region"(%region : !pdl.value) {"reg_name" = %reg_name}
    pdl.rewrite %root {
      %callee = pdl.attribute = @RemoveLocalRegion
      %opsegsize = pdl.attribute = array<i32: 1, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%region : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize}
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerRegionOf : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %fat_ptr = pdl.operand
    %root = pdl.operation "mid.region_of"(%fat_ptr : !pdl.value) -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @RegionOf
      %opsegsize = pdl.attribute = array<i32: 1, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%fat_ptr : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%ptr_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerWithRegion : benefit(1) {
    // Preserve the value and replace only the payload's upper 32-bit region ID.
    %ptr = pdl.type : !llvm.ptr
    %i32 = pdl.type : i32
    %bits = pdl.type : i192
    %union = pdl.type : !llvm.struct<(ptr, i192)>
    %source = pdl.operand : %ptr
    %region = pdl.operand : %ptr
    %root = pdl.operation "mid.with_region"(%source, %region : !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %loaded = pdl.operation "llvm.load"(%source : !pdl.value) -> (%union : !pdl.type)
      %value = pdl.result 0 of %loaded
      %position = pdl.attribute = array<i64: 1>
      %extracted = pdl.operation "llvm.extractvalue"(%value : !pdl.value) {"position" = %position} -> (%bits : !pdl.type)
      %payload = pdl.result 0 of %extracted
      %mask_attr = pdl.attribute = 1461501637330902918203684832716283019655932542975 : i192
      %mask_op = pdl.operation "arith.constant" {"value" = %mask_attr} -> (%bits : !pdl.type)
      %mask = pdl.result 0 of %mask_op
      %kept_op = pdl.operation "arith.andi"(%payload, %mask : !pdl.value, !pdl.value) -> (%bits : !pdl.type)
      %kept = pdl.result 0 of %kept_op
      %callee = pdl.attribute = @RegionId
      %segments = pdl.attribute = array<i32: 1, 0>
      %bundles = pdl.attribute = array<i32>
      %id_op = pdl.operation "placeholder.call"(%region : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%i32 : !pdl.type)
      %id = pdl.result 0 of %id_op
      %wide_op = pdl.operation "arith.extui"(%id : !pdl.value) -> (%bits : !pdl.type)
      %wide = pdl.result 0 of %wide_op
      %shift_attr = pdl.attribute = 160 : i192
      %shift_op = pdl.operation "arith.constant" {"value" = %shift_attr} -> (%bits : !pdl.type)
      %shift = pdl.result 0 of %shift_op
      %shifted_op = pdl.operation "arith.shli"(%wide, %shift : !pdl.value, !pdl.value) -> (%bits : !pdl.type)
      %shifted = pdl.result 0 of %shifted_op
      %combined_op = pdl.operation "arith.ori"(%kept, %shifted : !pdl.value, !pdl.value) -> (%bits : !pdl.type)
      %combined = pdl.result 0 of %combined_op
      %inserted = pdl.operation "llvm.insertvalue"(%value, %combined : !pdl.value, !pdl.value) {"position" = %position} -> (%union : !pdl.type)
      %result = pdl.result 0 of %inserted
      %wrapped = pdl.operation "mid.wrap"(%result : !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %wrapped
    }
  }
  pdl.pattern @LowerSetOutputRegionFrame : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %cells = pdl.operands
    %root = pdl.operation "mid.set_output_region_frame"(%cells : !pdl.range<value>) -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %num_cells = pdl.apply_native_rewrite "count_elements"(%cells : !pdl.range<value>) : !pdl.attribute
      %frame_type = pdl.apply_native_rewrite "array_from_size_and_type"(%num_cells, %ptr_type : !pdl.attribute, !pdl.type) : !pdl.type
      %frame_type_attr = pdl.apply_native_rewrite "type_to_type_attr"(%frame_type : !pdl.type) : !pdl.attribute
      %frame = pdl.operation "mid.alloc" {"typ" = %frame_type_attr} -> (%ptr_type : !pdl.type)
      %frame_result = pdl.result 0 of %frame
      %store_attrs = pdl.attribute = {tbaa = [#frame_tag]}
      pdl.apply_native_rewrite "store_operands_in_container"(%root, %frame_type_attr, %frame_result, %store_attrs : !pdl.operation, !pdl.attribute, !pdl.value, !pdl.attribute)
      %i32_type = pdl.type : i32
      %count = pdl.operation "arith.constant" {"value" = %num_cells} -> (%i32_type : !pdl.type)
      %count_result = pdl.result 0 of %count
      %one_attr = pdl.attribute = 1 : i32
      %one = pdl.operation "arith.constant" {"value" = %one_attr} -> (%i32_type : !pdl.type)
      %one_result = pdl.result 0 of %one
      %last = pdl.operation "arith.subi"(%count_result, %one_result : !pdl.value, !pdl.value) -> (%i32_type : !pdl.type)
      %last_result = pdl.result 0 of %last
      %i64_type = pdl.type : i64
      %wide = pdl.operation "arith.extui"(%last_result : !pdl.value) -> (%i64_type : !pdl.type)
      %wide_result = pdl.result 0 of %wide
      %slot = pdl.operation "mid.region_slice"(%frame_result, %wide_result : !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
      %slot_result = pdl.result 0 of %slot
      %cont = pdl.operation "mid.region_load"(%slot_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %cont_result = pdl.result 0 of %cont
      %null = pdl.operation "llvm.mlir.zero" -> (%ptr_type : !pdl.type)
      %null_result = pdl.result 0 of %null
      %install = pdl.operation "mid.region_install"(%frame_result, %null_result, %cont_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
      pdl.replace %root with %install
    }
  }
  pdl.pattern @LowerEmptyOutputFrame : benefit(2) {
    %ptr = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.set_output_region_frame" -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %empty = pdl.operation "mid.region_empty" -> (%ptr : !pdl.type)
      pdl.replace %root with %empty
    }
  }
  pdl.pattern @LowerRegionOutput : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.region_output" -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %index = pdl.attribute = 0 : i32
      %field = pdl.operation "mid.region_frame_field" {"index" = %index} -> (%ptr : !pdl.type)
      pdl.replace %root with %field
    }
  }

  pdl.pattern @LowerRegionInputs : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.region_inputs" -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %index = pdl.attribute = 1 : i32
      %field = pdl.operation "mid.region_frame_field" {"index" = %index} -> (%ptr : !pdl.type)
      pdl.replace %root with %field
    }
  }

  pdl.pattern @LowerRegionContinuation : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.region_continuation" -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %index = pdl.attribute = 2 : i32
      %field = pdl.operation "mid.region_frame_field" {"index" = %index} -> (%ptr : !pdl.type)
      pdl.replace %root with %field
    }
  }

  pdl.pattern @LowerRegionFrameField : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i32 = pdl.type : i32
    %index = pdl.attribute
    %root = pdl.operation "mid.region_frame_field" {"index" = %index} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %symbol = pdl.attribute = @output_region_frame
      %address = pdl.operation "llvm.mlir.addressof" {"global_name" = %symbol} -> (%ptr : !pdl.type)
      %address_result = pdl.result 0 of %address
      %tls_tag = pdl.attribute = [#active_frame_tag]
      %loaded = pdl.operation "llvm.load"(%address_result : !pdl.value) {"tbaa" = %tls_tag} -> (%ptr : !pdl.type)
      %frame = pdl.result 0 of %loaded
      %slot_elem = pdl.attribute = !llvm.ptr
      %position = pdl.operation "arith.constant" {"value" = %index} -> (%i32 : !pdl.type)
      %position_result = pdl.result 0 of %position
      %slot_indices = pdl.attribute = array<i32: -2147483648>
      %slot_op = pdl.operation "llvm.getelementptr"(%frame, %position_result : !pdl.value, !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      %tag = pdl.attribute = [#frame_tag]
      %value = pdl.operation "llvm.load"(%slot : !pdl.value) {"tbaa" = %tag} -> (%ptr : !pdl.type)
      pdl.replace %root with %value
    }
  }

  pdl.pattern @LowerRegionInput : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i32 = pdl.type : i32
    %index = pdl.attribute
    %root = pdl.operation "mid.region_input" {"index" = %index} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %value = pdl.operation "arith.constant" {"value" = %index} -> (%i32 : !pdl.type)
      %value_result = pdl.result 0 of %value
      %call_name = pdl.attribute = @InputRegionGroup
      %call_segments = pdl.attribute = array<i32: 1, 0>
      %call_bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%value_result : !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerRegionInputCell : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %group = pdl.operand
    %index = pdl.operand
    %fallback = pdl.operand
    %root = pdl.operation "mid.region_input_cell"(%group, %index, %fallback : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %call_name = pdl.attribute = @InputRegionCell
      %call_segments = pdl.attribute = array<i32: 3, 0>
      %call_bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%group, %index, %fallback : !pdl.value, !pdl.value, !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerRegionEmpty : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.region_empty" -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %symbol = pdl.attribute = @empty_region_frame
      %address = pdl.operation "llvm.mlir.addressof" {"global_name" = %symbol} -> (%ptr : !pdl.type)
      %frame = pdl.result 0 of %address
      %call_name = pdl.attribute = @SetOutputRegionFrame
      %call_segments = pdl.attribute = array<i32: 1, 0>
      %call_bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%frame : !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerRegionSlice : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i1 = pdl.type : i1
    %i64 = pdl.type : i64
    %group = pdl.operand
    %index = pdl.operand
    %root = pdl.operation "mid.region_slice"(%group, %index : !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %bits = pdl.operation "llvm.ptrtoint"(%group : !pdl.value) -> (%i64 : !pdl.type)
      %bits_result = pdl.result 0 of %bits
      %uniform = pdl.operation "arith.trunci"(%bits_result : !pdl.value) -> (%i1 : !pdl.type)
      %condition = pdl.result 0 of %uniform
      %zero_attr = pdl.attribute = 0 : i64
      %zero = pdl.operation "arith.constant" {"value" = %zero_attr} -> (%i64 : !pdl.type)
      %zero_result = pdl.result 0 of %zero
      %position = pdl.operation "arith.select"(%condition, %zero_result, %index : !pdl.value, !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %position_result = pdl.result 0 of %position
      %slot_elem = pdl.attribute = !llvm.ptr
      %slot_indices = pdl.attribute = array<i32: -2147483648>
      %slot_op = pdl.operation "llvm.getelementptr"(%group, %position_result : !pdl.value, !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      pdl.replace %root with (%slot : !pdl.value)
    }
  }

  pdl.pattern @LowerRegionView : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i1 = pdl.type : i1
    %i64 = pdl.type : i64
    %group = pdl.operand
    %count = pdl.operand
    %fallback = pdl.operand
    %root = pdl.operation "mid.region_view"(%group, %count, %fallback : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %zero_attr = pdl.attribute = 0 : i64
      %zero = pdl.operation "arith.constant" {"value" = %zero_attr} -> (%i64 : !pdl.type)
      %zero_result = pdl.result 0 of %zero
      %not_equal = pdl.attribute = 1 : i64
      %nonempty = pdl.operation "arith.cmpi"(%count, %zero_result : !pdl.value, !pdl.value) {"predicate" = %not_equal} -> (%i1 : !pdl.type)
      %condition = pdl.result 0 of %nonempty
      %safe = pdl.operation "arith.select"(%condition, %group, %fallback : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      %safe_result = pdl.result 0 of %safe
      pdl.replace %root with (%safe_result : !pdl.value)
    }
  }
  pdl.pattern @FoldRegionRead : benefit(2) {
    %ptr = pdl.type : !llvm.ptr
    %group = pdl.operand
    %index = pdl.operand
    %slice = pdl.operation "mid.region_slice"(%group, %index : !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    %slot = pdl.result 0 of %slice
    %root = pdl.operation "mid.region_load"(%slot : !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %read = pdl.operation "mid.region_read"(%group, %index : !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %read
    }
  }

  pdl.pattern @LowerRegionRead : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i1 = pdl.type : i1
    %i64 = pdl.type : i64
    %group = pdl.operand
    %index = pdl.operand
    %root = pdl.operation "mid.region_read"(%group, %index : !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %bits = pdl.operation "llvm.ptrtoint"(%group : !pdl.value) -> (%i64 : !pdl.type)
      %bits_result = pdl.result 0 of %bits
      %uniform = pdl.operation "arith.trunci"(%bits_result : !pdl.value) -> (%i1 : !pdl.type)
      %condition = pdl.result 0 of %uniform
      %mask_attr = pdl.attribute = -2 : i64
      %mask = pdl.operation "arith.constant" {"value" = %mask_attr} -> (%i64 : !pdl.type)
      %mask_result = pdl.result 0 of %mask
      %raw = pdl.operation "arith.andi"(%bits_result, %mask_result : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %raw_result = pdl.result 0 of %raw
      %address = pdl.operation "llvm.inttoptr"(%raw_result : !pdl.value) -> (%ptr : !pdl.type)
      %address_result = pdl.result 0 of %address
      %zero_attr = pdl.attribute = 0 : i64
      %zero = pdl.operation "arith.constant" {"value" = %zero_attr} -> (%i64 : !pdl.type)
      %zero_result = pdl.result 0 of %zero
      %position = pdl.operation "arith.select"(%condition, %zero_result, %index : !pdl.value, !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %position_result = pdl.result 0 of %position
      %slot_elem = pdl.attribute = !llvm.ptr
      %slot_indices = pdl.attribute = array<i32: -2147483648>
      %slot = pdl.operation "llvm.getelementptr"(%address_result, %position_result : !pdl.value, !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot_result = pdl.result 0 of %slot
      %tag = pdl.attribute = [#frame_tag]
      %load = pdl.operation "llvm.load"(%slot_result : !pdl.value) {"tbaa" = %tag} -> (%ptr : !pdl.type)
      pdl.replace %root with %load
    }
  }

  pdl.pattern @LowerRegionLoad : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %group = pdl.operand
    %root = pdl.operation "mid.region_load"(%group : !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %zero_attr = pdl.attribute = 0 : i64
      %zero = pdl.operation "arith.constant" {"value" = %zero_attr} -> (%i64 : !pdl.type)
      %zero_result = pdl.result 0 of %zero
      %read = pdl.operation "mid.region_read"(%group, %zero_result : !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %read
    }
  }

  // A scalar has no storage, but generic return code may still read its root slot.
  pdl.pattern @LowerRegionScalar : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %cell_type = pdl.type : !llvm.struct<(ptr, ptr)>
    %root = pdl.operation "mid.region_scalar" -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %schema = pdl.attribute = !llvm.struct<(ptr, ptr)>
      %cell_op = pdl.operation "mid.alloc" {"typ" = %schema} -> (%ptr : !pdl.type)
      %cell = pdl.result 0 of %cell_op
      %empty_op = pdl.operation "llvm.mlir.zero" -> (%cell_type : !pdl.type)
      %empty = pdl.result 0 of %empty_op
      %store = pdl.operation "llvm.store"(%empty, %cell : !pdl.value, !pdl.value)
      %table = pdl.operation "mid.region_table"(%cell : !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %table
    }
  }

  // A tagged one-cell table broadcasts an already-coalesced destination.
  pdl.pattern @LowerRegionUniform : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %cell = pdl.operand
    %root = pdl.operation "mid.region_uniform"(%cell : !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %table = pdl.operation "mid.region_table"(%cell : !pdl.value) -> (%ptr : !pdl.type)
      %table_result = pdl.result 0 of %table
      %bits = pdl.operation "llvm.ptrtoint"(%table_result : !pdl.value) -> (%i64 : !pdl.type)
      %bits_result = pdl.result 0 of %bits
      %one_attr = pdl.attribute = 1 : i64
      %one = pdl.operation "arith.constant" {"value" = %one_attr} -> (%i64 : !pdl.type)
      %one_result = pdl.result 0 of %one
      %tagged = pdl.operation "arith.ori"(%bits_result, %one_result : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %tagged_result = pdl.result 0 of %tagged
      %group = pdl.operation "llvm.inttoptr"(%tagged_result : !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %group
    }
  }

  pdl.pattern @LowerRegionSizeEmpty : benefit(2) {
    %i64 = pdl.type : i64
    %base = pdl.attribute
    %root = pdl.operation "mid.region_size" {"base" = %base} -> (%i64 : !pdl.type)
    pdl.rewrite %root {
      %value = pdl.operation "arith.constant" {"value" = %base} -> (%i64 : !pdl.type)
      pdl.replace %root with %value
    }
  }

  pdl.pattern @LowerRegionSize : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %base = pdl.attribute
    %minimum = pdl.attribute
    %first = pdl.operand
    %rest = pdl.operands
    %root = pdl.operation "mid.region_size"(%first, %rest : !pdl.value, !pdl.range<value>) {"base" = %base, "minimum" = %minimum} -> (%i64 : !pdl.type)
    pdl.rewrite %root {
      %slot_elem = pdl.attribute = i64
      %slot_indices = pdl.attribute = array<i32: -1>
      %slot_op = pdl.operation "llvm.getelementptr"(%first : !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      %load = pdl.operation "llvm.load"(%slot : !pdl.value) -> (%i64 : !pdl.type)
      %value = pdl.result 0 of %load
      %lower = pdl.operation "arith.constant" {"value" = %minimum} -> (%i64 : !pdl.type)
      %lower_result = pdl.result 0 of %lower
      %bound = pdl.operation "arith.maxui"(%value, %lower_result : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %bounded = pdl.result 0 of %bound
      %tail = pdl.operation "mid.region_size"(%rest : !pdl.range<value>) {"base" = %base, "minimum" = %minimum} -> (%i64 : !pdl.type)
      %tail_result = pdl.result 0 of %tail
      %sum = pdl.operation "arith.addi"(%bounded, %tail_result : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      pdl.replace %root with %sum
    }
  }

  pdl.pattern @LowerRegionSumEmpty : benefit(2) {
    %i64 = pdl.type : i64
    %base = pdl.attribute
    %root = pdl.operation "mid.region_sum" {"base" = %base} -> (%i64 : !pdl.type)
    pdl.rewrite %root {
      %value = pdl.operation "arith.constant" {"value" = %base} -> (%i64 : !pdl.type)
      pdl.replace %root with %value
    }
  }

  pdl.pattern @LowerRegionSum : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %base = pdl.attribute
    %first = pdl.operand
    %rest = pdl.operands
    %root = pdl.operation "mid.region_sum"(%first, %rest : !pdl.value, !pdl.range<value>) {"base" = %base} -> (%i64 : !pdl.type)
    pdl.rewrite %root {
      %tail = pdl.operation "mid.region_sum"(%rest : !pdl.range<value>) {"base" = %base} -> (%i64 : !pdl.type)
      %tail_result = pdl.result 0 of %tail
      %sum = pdl.operation "arith.addi"(%first, %tail_result : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      pdl.replace %root with %sum
    }
  }

  pdl.pattern @LowerRegionPresent : benefit(1) {
    %i64 = pdl.type : i64
    %group = pdl.operand
    %count = pdl.operand
    %root = pdl.operation "mid.region_present"(%group, %count : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
    pdl.rewrite %root {
      %zero_attr = pdl.attribute = 0 : i64
      %zero_op = pdl.operation "arith.constant" {"value" = %zero_attr} -> (%i64 : !pdl.type)
      %zero = pdl.result 0 of %zero_op
      %i1 = pdl.type : i1
      %address = pdl.operation "llvm.ptrtoint"(%group : !pdl.value) -> (%i64 : !pdl.type)
      %address_result = pdl.result 0 of %address
      %ne = pdl.attribute = 1 : i64
      %present = pdl.operation "arith.cmpi"(%address_result, %zero : !pdl.value, !pdl.value) {"predicate" = %ne} -> (%i1 : !pdl.type)
      %condition = pdl.result 0 of %present
      %value = pdl.operation "arith.select"(%condition, %count, %zero : !pdl.value, !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      pdl.replace %root with %value
    }
  }

  pdl.pattern @LowerRegionGroup : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %count = pdl.operand
    %root = pdl.operation "mid.region_group"(%count : !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %element = pdl.attribute = !llvm.ptr
      %alignment = pdl.attribute = 8 : i64
      %array = pdl.operation "llvm.alloca"(%count : !pdl.value) {"elem_type" = %element, "alignment" = %alignment} -> (%ptr : !pdl.type)
      pdl.replace %root with %array
    }
  }

  pdl.pattern @LowerRegionTable : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %values = pdl.operands
    %root = pdl.operation "mid.region_table"(%values : !pdl.range<value>) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %count = pdl.apply_native_rewrite "count_elements"(%values : !pdl.range<value>) : !pdl.attribute
      %array_type = pdl.apply_native_rewrite "array_from_size_and_type"(%count, %ptr : !pdl.attribute, !pdl.type) : !pdl.type
      %schema = pdl.apply_native_rewrite "type_to_type_attr"(%array_type : !pdl.type) : !pdl.attribute
      %array = pdl.operation "mid.alloc" {"typ" = %schema} -> (%ptr : !pdl.type)
      %address = pdl.result 0 of %array
      %store_attrs = pdl.attribute = {tbaa = [#frame_tag]}
      pdl.apply_native_rewrite "store_operands_in_container"(%root, %schema, %address, %store_attrs : !pdl.operation, !pdl.attribute, !pdl.value, !pdl.attribute)
      pdl.replace %root with (%address : !pdl.value)
    }
  }

  pdl.pattern @LowerRegionStore : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %target = pdl.operand
    %index = pdl.operand
    %value = pdl.operand
    %root = pdl.operation "mid.region_store"(%target, %index, %value : !pdl.value, !pdl.value, !pdl.value)
    pdl.rewrite %root {
      %slot_elem = pdl.attribute = !llvm.ptr
      %slot_indices = pdl.attribute = array<i32: -2147483648>
      %slot_op = pdl.operation "llvm.getelementptr"(%target, %index : !pdl.value, !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      %tag = pdl.attribute = [#frame_tag]
      %store = pdl.operation "llvm.store"(%value, %slot : !pdl.value, !pdl.value) {"tbaa" = %tag}
      pdl.replace %root with %store
    }
  }

  pdl.pattern @LowerRegionCopy : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %target = pdl.operand
    %index = pdl.operand
    %value = pdl.operand
    %count = pdl.operand
    %root = pdl.operation "mid.region_copy"(%target, %index, %value, %count : !pdl.value, !pdl.value, !pdl.value, !pdl.value)
    pdl.rewrite %root {
      %slot_elem = pdl.attribute = !llvm.ptr
      %slot_indices = pdl.attribute = array<i32: -2147483648>
      %slot_op = pdl.operation "llvm.getelementptr"(%target, %index : !pdl.value, !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      %call_name = pdl.attribute = @CopyRegionCells
      %call_segments = pdl.attribute = array<i32: 3, 0>
      %call_bundles = pdl.attribute = array<i32>
      %copy = pdl.operation "placeholder.call"(%slot, %value, %count : !pdl.value, !pdl.value, !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles}
      pdl.replace %root with %copy
    }
  }

  pdl.pattern @LowerRegionFill : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %target = pdl.operand
    %index = pdl.operand
    %value = pdl.operand
    %count = pdl.operand
    %root = pdl.operation "mid.region_fill"(%target, %index, %value, %count : !pdl.value, !pdl.value, !pdl.value, !pdl.value)
    pdl.rewrite %root {
      %slot_elem = pdl.attribute = !llvm.ptr
      %slot_indices = pdl.attribute = array<i32: -2147483648>
      %slot_op = pdl.operation "llvm.getelementptr"(%target, %index : !pdl.value, !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      %call_name = pdl.attribute = @FillRegionCells
      %call_segments = pdl.attribute = array<i32: 3, 0>
      %call_bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%slot, %value, %count : !pdl.value, !pdl.value, !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles}
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerForwardContinuation : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.forward_continuation" -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %null_op = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      %null = pdl.result 0 of %null_op
      %cont_op = pdl.operation "mid.region_continuation" -> (%ptr : !pdl.type)
      %cont = pdl.result 0 of %cont_op
      %frame = pdl.operation "mid.region_install"(%null, %null, %cont : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %frame
    }
  }

  pdl.pattern @LowerRegionInstall : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %outputs = pdl.operand
    %inputs = pdl.operand
    %continuation = pdl.operand
    %root = pdl.operation "mid.region_install"(%outputs, %inputs, %continuation : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %schema = pdl.attribute = !llvm.array<3 x ptr>
      %header = pdl.operation "mid.alloc" {"typ" = %schema} -> (%ptr : !pdl.type)
      %frame = pdl.result 0 of %header
      %tag = pdl.attribute = [#frame_tag]
      %slot0_elem = pdl.attribute = !llvm.ptr
      %slot0_indices = pdl.attribute = array<i32: 0>
      %slot0_op = pdl.operation "llvm.getelementptr"(%frame : !pdl.value) {"elem_type" = %slot0_elem, "rawConstantIndices" = %slot0_indices} -> (%ptr : !pdl.type)
      %slot0 = pdl.result 0 of %slot0_op
      %store0 = pdl.operation "llvm.store"(%outputs, %slot0 : !pdl.value, !pdl.value) {"tbaa" = %tag}
      %slot1_elem = pdl.attribute = !llvm.ptr
      %slot1_indices = pdl.attribute = array<i32: 1>
      %slot1_op = pdl.operation "llvm.getelementptr"(%frame : !pdl.value) {"elem_type" = %slot1_elem, "rawConstantIndices" = %slot1_indices} -> (%ptr : !pdl.type)
      %slot1 = pdl.result 0 of %slot1_op
      %store1 = pdl.operation "llvm.store"(%inputs, %slot1 : !pdl.value, !pdl.value) {"tbaa" = %tag}
      %slot2_elem = pdl.attribute = !llvm.ptr
      %slot2_indices = pdl.attribute = array<i32: 2>
      %slot2_op = pdl.operation "llvm.getelementptr"(%frame : !pdl.value) {"elem_type" = %slot2_elem, "rawConstantIndices" = %slot2_indices} -> (%ptr : !pdl.type)
      %slot2 = pdl.result 0 of %slot2_op
      %store2 = pdl.operation "llvm.store"(%continuation, %slot2 : !pdl.value, !pdl.value) {"tbaa" = %tag}
      %call_name = pdl.attribute = @SetOutputRegionFrame
      %call_segments = pdl.attribute = array<i32: 1, 0>
      %call_bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%frame : !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerRegionResume : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %saved = pdl.operand
    %cont = pdl.operand
    %root = pdl.operation "mid.region_resume"(%saved, %cont : !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %outputs_op = pdl.operation "llvm.load"(%saved : !pdl.value) -> (%ptr : !pdl.type)
      %outputs = pdl.result 0 of %outputs_op
      %slot_elem = pdl.attribute = !llvm.ptr
      %slot_indices = pdl.attribute = array<i32: 1>
      %slot_op = pdl.operation "llvm.getelementptr"(%saved : !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      %inputs_op = pdl.operation "llvm.load"(%slot : !pdl.value) -> (%ptr : !pdl.type)
      %inputs = pdl.result 0 of %inputs_op
      %frame = pdl.operation "mid.region_install"(%outputs, %inputs, %cont : !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %frame
    }
  }

  pdl.pattern @LowerRegionCapture : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %owner = pdl.operand
    %size = pdl.operand
    %count = pdl.attribute
    %root = pdl.operation "mid.region_capture"(%owner, %size : !pdl.value, !pdl.value) {"count" = %count} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %i32 = pdl.type : i32
      %count32 = pdl.operation "arith.constant" {"value" = %count} -> (%i32 : !pdl.type)
      %count32_result = pdl.result 0 of %count32
      %count64 = pdl.operation "arith.extui"(%count32_result : !pdl.value) -> (%i64 : !pdl.type)
      %length = pdl.result 0 of %count64
      %eight_attr = pdl.attribute = 8 : i64
      %eight_op = pdl.operation "arith.constant" {"value" = %eight_attr} -> (%i64 : !pdl.type)
      %eight = pdl.result 0 of %eight_op
      %table_bytes_op = pdl.operation "arith.muli"(%length, %eight : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %table_bytes = pdl.result 0 of %table_bytes_op
      %header_attr = pdl.attribute = 24 : i64
      %header_op = pdl.operation "arith.constant" {"value" = %header_attr} -> (%i64 : !pdl.type)
      %header = pdl.result 0 of %header_op
      %prefix_op = pdl.operation "arith.addi"(%table_bytes, %header : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %prefix = pdl.result 0 of %prefix_op
      %cells_bytes_op = pdl.operation "arith.muli"(%size, %header : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %cells_bytes = pdl.result 0 of %cells_bytes_op
      %bytes_op = pdl.operation "arith.addi"(%prefix, %cells_bytes : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %bytes = pdl.result 0 of %bytes_op
      %call_name = pdl.attribute = @Allocate
      %call_segments = pdl.attribute = array<i32: 2, 0>
      %call_bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%owner, %bytes : !pdl.value, !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles} -> (%ptr : !pdl.type)
      %frame = pdl.result 0 of %call
      %table_elem = pdl.attribute = i8
      %table_indices = pdl.attribute = array<i32: 24>
      %table_op = pdl.operation "llvm.getelementptr"(%frame : !pdl.value) {"elem_type" = %table_elem, "rawConstantIndices" = %table_indices} -> (%ptr : !pdl.type)
      %table = pdl.result 0 of %table_op
      %null_op = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      %null = pdl.result 0 of %null_op
      %field0_elem = pdl.attribute = !llvm.ptr
      %field0_indices = pdl.attribute = array<i32: 0>
      %field0_op = pdl.operation "llvm.getelementptr"(%frame : !pdl.value) {"elem_type" = %field0_elem, "rawConstantIndices" = %field0_indices} -> (%ptr : !pdl.type)
      %field0 = pdl.result 0 of %field0_op
      %store0 = pdl.operation "llvm.store"(%null, %field0 : !pdl.value, !pdl.value)
      %field1_elem = pdl.attribute = !llvm.ptr
      %field1_indices = pdl.attribute = array<i32: 1>
      %field1_op = pdl.operation "llvm.getelementptr"(%frame : !pdl.value) {"elem_type" = %field1_elem, "rawConstantIndices" = %field1_indices} -> (%ptr : !pdl.type)
      %field1 = pdl.result 0 of %field1_op
      %store1 = pdl.operation "llvm.store"(%table, %field1 : !pdl.value, !pdl.value)
      %field2_elem = pdl.attribute = !llvm.ptr
      %field2_indices = pdl.attribute = array<i32: 2>
      %field2_op = pdl.operation "llvm.getelementptr"(%frame : !pdl.value) {"elem_type" = %field2_elem, "rawConstantIndices" = %field2_indices} -> (%ptr : !pdl.type)
      %field2 = pdl.result 0 of %field2_op
      %store2 = pdl.operation "llvm.store"(%null, %field2 : !pdl.value, !pdl.value)
      pdl.replace %root with (%frame : !pdl.value)
    }
  }

  pdl.pattern @LowerRegionCaptureGroup : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %frame = pdl.operand
    %source = pdl.operand
    %count = pdl.operand
    %offset = pdl.operand
    %inputs = pdl.attribute
    %root = pdl.operation "mid.region_capture_group"(%frame, %source, %count, %offset : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"inputs" = %inputs} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %i32 = pdl.type : i32
      %count32 = pdl.operation "arith.constant" {"value" = %inputs} -> (%i32 : !pdl.type)
      %count32_result = pdl.result 0 of %count32
      %count64 = pdl.operation "arith.extui"(%count32_result : !pdl.value) -> (%i64 : !pdl.type)
      %length = pdl.result 0 of %count64
      %eight_attr = pdl.attribute = 8 : i64
      %eight_op = pdl.operation "arith.constant" {"value" = %eight_attr} -> (%i64 : !pdl.type)
      %eight = pdl.result 0 of %eight_op
      %table_bytes_op = pdl.operation "arith.muli"(%length, %eight : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %table_bytes = pdl.result 0 of %table_bytes_op
      %header_attr = pdl.attribute = 24 : i64
      %header_op = pdl.operation "arith.constant" {"value" = %header_attr} -> (%i64 : !pdl.type)
      %header = pdl.result 0 of %header_op
      %prefix_op = pdl.operation "arith.addi"(%table_bytes, %header : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %prefix = pdl.result 0 of %prefix_op
      %cells_offset_op = pdl.operation "arith.muli"(%offset, %header : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %cells_offset = pdl.result 0 of %cells_offset_op
      %position_op = pdl.operation "arith.addi"(%prefix, %cells_offset : !pdl.value, !pdl.value) -> (%i64 : !pdl.type)
      %position = pdl.result 0 of %position_op
      %target_elem = pdl.attribute = i8
      %target_indices = pdl.attribute = array<i32: -2147483648>
      %target_op = pdl.operation "llvm.getelementptr"(%frame, %position : !pdl.value, !pdl.value) {"elem_type" = %target_elem, "rawConstantIndices" = %target_indices} -> (%ptr : !pdl.type)
      %target = pdl.result 0 of %target_op
      %call_name = pdl.attribute = @FreezeRegionGroup
      %call_segments = pdl.attribute = array<i32: 3, 0>
      %call_bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%target, %source, %count : !pdl.value, !pdl.value, !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerRegionCaptureStore : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i32 = pdl.type : i32
    %frame = pdl.operand
    %group = pdl.operand
    %index = pdl.attribute
    %root = pdl.operation "mid.region_capture_store"(%frame, %group : !pdl.value, !pdl.value) {"index" = %index}
    pdl.rewrite %root {
      %table_elem = pdl.attribute = i8
      %table_indices = pdl.attribute = array<i32: 24>
      %table_op = pdl.operation "llvm.getelementptr"(%frame : !pdl.value) {"elem_type" = %table_elem, "rawConstantIndices" = %table_indices} -> (%ptr : !pdl.type)
      %table = pdl.result 0 of %table_op
      %position_op = pdl.operation "arith.constant" {"value" = %index} -> (%i32 : !pdl.type)
      %position = pdl.result 0 of %position_op
      %slot_elem = pdl.attribute = !llvm.ptr
      %slot_indices = pdl.attribute = array<i32: -2147483648>
      %slot_op = pdl.operation "llvm.getelementptr"(%table, %position : !pdl.value, !pdl.value) {"elem_type" = %slot_elem, "rawConstantIndices" = %slot_indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      %store = pdl.operation "llvm.store"(%group, %slot : !pdl.value, !pdl.value)
      pdl.replace %root with %store
    }
  }

  pdl.pattern @LowerRegionAdapter : benefit(1) {
    %name = pdl.attribute
    %type = pdl.attribute
    %root = pdl.operation "mid.region_adapter" {"sym_name" = %name, "function_type" = %type}
    pdl.rewrite %root {
      %inline = pdl.attribute = ["alwaysinline"]
      %function = pdl.operation "func.func" {"sym_name" = %name, "function_type" = %type, "passthrough" = %inline}
      %with_region = pdl.apply_native_rewrite "add_region"(%function : !pdl.operation) : !pdl.operation
      pdl.apply_native_rewrite "transfer_region"(%root, %with_region : !pdl.operation, !pdl.operation)
      pdl.erase %function
      pdl.replace %root with %with_region
    }
  }

  pdl.pattern @LowerTypeMatch : benefit(1) {
    %source = pdl.operand
    %target = pdl.operand
    %exact = pdl.operand
    %result_type = pdl.type
    %root = pdl.operation "mid.type_match"(%source, %target, %exact : !pdl.value, !pdl.value, !pdl.value) -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @type_match
      %segments = pdl.attribute = array<i32: 3, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "llvm.call"(%source, %target, %exact : !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%result_type : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerTypeValueMatch : benefit(1) {
    %source = pdl.operand
    %target = pdl.operand
    %result_type = pdl.type
    %root = pdl.operation "mid.type_value_match"(%source, %target : !pdl.value, !pdl.value) -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @type_value
      %segments = pdl.attribute = array<i32: 2, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "llvm.call"(%source, %target : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%result_type : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerTypeRank : benefit(1) {
    %vptr = pdl.operand
    %source = pdl.operand
    %declared = pdl.operand
    %target = pdl.operand
    %result_type = pdl.type
    %root = pdl.operation "mid.type_rank"(%vptr, %source, %declared, %target : !pdl.value, !pdl.value, !pdl.value, !pdl.value) -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @type_rank
      %segments = pdl.attribute = array<i32: 4, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "llvm.call"(%vptr, %source, %declared, %target : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%result_type : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerCoroBind : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %i32 = pdl.type : i32
    %owner = pdl.operand
    %start = pdl.operand
    %function = pdl.operand
    %values = pdl.operands
    %entry = pdl.attribute
    %schema = pdl.attribute
    %function_type = pdl.attribute
    %call_name = pdl.attribute
    %root = pdl.operation "mid.coro_bind"(%owner, %start, %function, %values : !pdl.value, !pdl.value, !pdl.value, !pdl.range<value>) {"entry" = %entry, "schema" = %schema, "factory" = %call_name, "function_type" = %function_type} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %target = pdl.operation "mid.function_entry"(%function : !pdl.value) {"typ" = %function_type} -> (%ptr : !pdl.type)
      %target_result = pdl.result 0 of %target
      %address_op = pdl.operation "mid.addr_of" {"global_name" = %entry} -> (%ptr : !pdl.type)
      %entry_address = pdl.result 0 of %address_op
      %size_op = pdl.operation "mid.type_size" {"typ" = %schema} -> (%i64 : !pdl.type)
      %bytes = pdl.result 0 of %size_op
      %call_segments = pdl.attribute = array<i32: 4, 0>
      %call_bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%owner, %entry_address, %start, %bytes : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"callee" = %call_name, "operandSegmentSizes" = %call_segments, "op_bundle_sizes" = %call_bundles} -> (%ptr : !pdl.type)
      %state = pdl.result 0 of %call
      %storage_name = pdl.attribute = @EffectArgs
      %storage_segments = pdl.attribute = array<i32: 1, 0>
      %storage_bundles = pdl.attribute = array<i32>
      %storage = pdl.operation "placeholder.call"(%state : !pdl.value) {"callee" = %storage_name, "operandSegmentSizes" = %storage_segments, "op_bundle_sizes" = %storage_bundles} -> (%ptr : !pdl.type)
      %destination = pdl.result 0 of %storage
      %zero_attr = pdl.attribute = 0 : i32
      %zero_op = pdl.operation "arith.constant" {"value" = %zero_attr} -> (%i32 : !pdl.type)
      %zero = pdl.result 0 of %zero_op
      %store = pdl.operation "mid.store_fields"(%destination, %zero, %target_result, %values : !pdl.value, !pdl.value, !pdl.value, !pdl.range<value>) {"schema" = %schema}
      pdl.replace %root with (%state : !pdl.value)
    }
  }

  pdl.pattern @LowerFunctionEntry : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %function = pdl.operand
    %schema = pdl.attribute
    %root = pdl.operation "mid.function_entry"(%function : !pdl.value) {"typ" = %schema} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %type = pdl.apply_native_rewrite "type_attr_to_type"(%schema : !pdl.attribute) : !pdl.type
      %unwrap = pdl.operation "mid.unwrap"(%function : !pdl.value) -> (%type : !pdl.type)
      %value = pdl.result 0 of %unwrap
      %position = pdl.attribute = array<i64: 0>
      %entry = pdl.operation "llvm.extractvalue"(%value : !pdl.value) {"position" = %position} -> (%ptr : !pdl.type)
      pdl.replace %root with %entry
    }
  }
  pdl.pattern @LowerCoroNew : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %owner = pdl.operand
    %function = pdl.operand
    %start = pdl.operand
    %schema = pdl.attribute
    %callee = pdl.attribute
    %root = pdl.operation "mid.coro_new"(%owner, %function, %start : !pdl.value, !pdl.value, !pdl.value) {"factory" = %callee, "function_type" = %schema} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %entry = pdl.operation "mid.function_entry"(%function : !pdl.value) {"typ" = %schema} -> (%ptr : !pdl.type)
      %entry_result = pdl.result 0 of %entry
      %segments = pdl.attribute = array<i32: 3, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%owner, %entry_result, %start : !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerCoroBindHandler : benefit(1) {
    %i32 = pdl.type : i32
    %state = pdl.operand
    %binding = pdl.operand
    %index = pdl.attribute
    %root = pdl.operation "mid.coro_bind_handler"(%state, %binding : !pdl.value, !pdl.value) {"index" = %index}
    pdl.rewrite %root {
      %slot = pdl.operation "arith.constant" {"value" = %index} -> (%i32 : !pdl.type)
      %slot_result = pdl.result 0 of %slot
      %callee = pdl.attribute = @EffectBind
      %segments = pdl.attribute = array<i32: 3, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%state, %slot_result, %binding : !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles}
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerStoreFieldsEmpty : benefit(2) {
    %target = pdl.operand
    %index = pdl.operand
    %root = pdl.operation "mid.store_fields"(%target, %index : !pdl.value, !pdl.value)
    pdl.rewrite %root {
      pdl.erase %root
    }
  }

  pdl.pattern @LowerStoreFields : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %i32 = pdl.type : i32
    %target = pdl.operand
    %index = pdl.operand
    %value = pdl.operand
    %rest = pdl.operands
    %schema = pdl.attribute
    %root = pdl.operation "mid.store_fields"(%target, %index, %value, %rest : !pdl.value, !pdl.value, !pdl.value, !pdl.range<value>) {"schema" = %schema}
    pdl.rewrite %root {
      %indices = pdl.attribute = array<i32: 0, -2147483648>
      %slot_op = pdl.operation "llvm.getelementptr"(%target, %index : !pdl.value, !pdl.value) {"elem_type" = %schema, "rawConstantIndices" = %indices} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slot_op
      %one_attr = pdl.attribute = 1 : i32
      %one_op = pdl.operation "arith.constant" {"value" = %one_attr} -> (%i32 : !pdl.type)
      %one = pdl.result 0 of %one_op
      %next_op = pdl.operation "arith.addi"(%index, %one : !pdl.value, !pdl.value) -> (%i32 : !pdl.type)
      %next = pdl.result 0 of %next_op
      %alignment = pdl.attribute = 1 : i64
      %store = pdl.operation "llvm.store"(%value, %slot : !pdl.value, !pdl.value) {"alignment" = %alignment}
      %tail = pdl.operation "mid.store_fields"(%target, %next, %rest : !pdl.value, !pdl.value, !pdl.range<value>) {"schema" = %schema}
      pdl.replace %root with %tail
    }
  }

  pdl.pattern @LowerRestoreOutputRegionFrame : benefit(1) {
    %previous = pdl.operand
    %root = pdl.operation "mid.restore_output_region_frame"(%previous : !pdl.value)
    pdl.rewrite %root {
      %callee = pdl.attribute = @RestoreOutputRegionFrame
      %opsegsize = pdl.attribute = array<i32: 1, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%previous : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize}
      pdl.replace %root with %call
    }
  }
  pdl.pattern @LowerOutputRegion : benefit(1) {
    %index = pdl.attribute
    %i32_type = pdl.type : i32
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.output_region" {"index" = %index} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %constant = pdl.operation "arith.constant" {"value" = %index} -> (%i32_type : !pdl.type)
      %constant_result = pdl.result 0 of %constant
      %callee = pdl.attribute = @OutputRegion
      %opsegsize = pdl.attribute = array<i32: 1, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%constant_result : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%ptr_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerOutputRegionSlot : benefit(1) {
    %index = pdl.attribute
    %i32_type = pdl.type : i32
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.output_region_slot" {"index" = %index} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %constant = pdl.operation "arith.constant" {"value" = %index} -> (%i32_type : !pdl.type)
      %constant_result = pdl.result 0 of %constant
      %callee = pdl.attribute = @OutputRegionSlot
      %opsegsize = pdl.attribute = array<i32: 1, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%constant_result : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%ptr_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerMaterializeRegion : benefit(1) {
    %cell = pdl.operand
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.materialize_region"(%cell : !pdl.value) -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %ptr_attr = pdl.attribute = !llvm.ptr
      %indices = pdl.attribute = array<i32: 1>
      %slot = pdl.operation "llvm.getelementptr"(%cell : !pdl.value) {"elem_type" = %ptr_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %slot_result = pdl.result 0 of %slot
      %boundary = pdl.operation "llvm.load"(%slot_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %boundary_result = pdl.result 0 of %boundary
      %callee = pdl.attribute = @MaterializeRegion
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%cell, %boundary_result : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%ptr_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerResetRegion : benefit(1) {
    %reg_name = pdl.attribute
    %operands = pdl.operands
    %root = pdl.operation "mid.reset_region"(%operands : !pdl.range<value>) {"reg_name" = %reg_name}
    pdl.rewrite %root {
      pdl.erase %root
    }
  }
  pdl.pattern @cttz : benefit(1) {
    %tuple = pdl.operand
    %tupl_type_attr = pdl.attribute
    %int_type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.cttz"(%tuple : !pdl.value) {"tupl_type" = %tupl_type_attr, "int_type" = %int_type_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %tupl_type = pdl.apply_native_rewrite "type_attr_to_type"(%tupl_type_attr : !pdl.attribute) : !pdl.type
      %int_type = pdl.apply_native_rewrite "type_attr_to_type"(%int_type_attr : !pdl.attribute) : !pdl.type
      %false = pdl.attribute = false
      %alloca = pdl.operation "mid.alloc" {"typ" = %int_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %load = pdl.operation "llvm.load"(%tuple : !pdl.value) -> (%tupl_type : !pdl.type)
      %load_result = pdl.result 0 of %load
      %cast = pdl.operation "llvm.bitcast"(%load_result : !pdl.value) -> (%int_type : !pdl.type)
      %cast_result = pdl.result 0 of %cast
      %cttz = pdl.operation "llvm.intr.cttz"(%cast_result : !pdl.value) {"is_zero_poison" = %false} -> (%int_type : !pdl.type)
      %cttz_rsult = pdl.result 0 of %cttz
      %store = pdl.operation "llvm.store"(%cttz_rsult, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @ctlz : benefit(1) {
    %tuple = pdl.operand
    %tupl_type_attr = pdl.attribute
    %int_type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %i1_type = pdl.type : i1
    %i32_type = pdl.type : i32
    %i32_type_attr = pdl.attribute = i32
    %root = pdl.operation "mid.ctlz"(%tuple : !pdl.value) {"tupl_type" = %tupl_type_attr, "int_type" = %int_type_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %tupl_type = pdl.apply_native_rewrite "type_attr_to_type"(%tupl_type_attr : !pdl.attribute) : !pdl.type
      %int_type = pdl.apply_native_rewrite "type_attr_to_type"(%int_type_attr : !pdl.attribute) : !pdl.type
      %false = pdl.attribute = false
      %alloca = pdl.operation "mid.alloc" {"typ" = %i32_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %load = pdl.operation "llvm.load"(%tuple : !pdl.value) -> (%tupl_type : !pdl.type)
      %load_result = pdl.result 0 of %load
      %cast = pdl.operation "llvm.bitcast"(%load_result : !pdl.value) -> (%int_type : !pdl.type)
      %cast_result = pdl.result 0 of %cast
      %ctlz = pdl.operation "llvm.intr.ctlz"(%cast_result : !pdl.value) {"is_zero_poison" = %false} -> (%i32_type : !pdl.type)
      %ctlz_rsult = pdl.result 0 of %ctlz
      %store = pdl.operation "llvm.store"(%ctlz_rsult, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @blsr : benefit(1) {
    %tuple = pdl.operand
    %tupl_type_attr = pdl.attribute
    %int_type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.blsr"(%tuple : !pdl.value) {"tupl_type" = %tupl_type_attr, "int_type" = %int_type_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %tupl_type = pdl.apply_native_rewrite "type_attr_to_type"(%tupl_type_attr : !pdl.attribute) : !pdl.type
      %int_type = pdl.apply_native_rewrite "type_attr_to_type"(%int_type_attr : !pdl.attribute) : !pdl.type

      %alloca = pdl.operation "mid.alloc" {"typ" = %tupl_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %load = pdl.operation "llvm.load"(%tuple : !pdl.value) -> (%tupl_type : !pdl.type)
      %load_result = pdl.result 0 of %load
      %cast = pdl.operation "llvm.bitcast"(%load_result : !pdl.value) -> (%int_type : !pdl.type)
      %cast_result = pdl.result 0 of %cast
      %one_attr = pdl.attribute = 1
      %one_const = pdl.operation "llvm.mlir.constant" {"value" = %one_attr} -> (%int_type : !pdl.type)
      %one = pdl.result 0 of %one_const
      %minus_one = pdl.operation "llvm.sub"(%cast_result, %one : !pdl.value, !pdl.value) -> (%int_type : !pdl.type)
      %minus_one_result = pdl.result 0 of %minus_one
      %and = pdl.operation "llvm.and"(%cast_result, %minus_one_result : !pdl.value, !pdl.value) -> (%int_type : !pdl.type)
      %and_result = pdl.result 0 of %and
      %store = pdl.operation "llvm.store"(%and_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerStoreBoolBuffer : benefit(1) {
    %byte_tupl_type_attr = pdl.attribute
    %tupl_type_attr = pdl.attribute
    %tuple = pdl.operand
    %buffer = pdl.operand
    %root = pdl.operation "mid.store_bool_buffer"(%tuple, %buffer : !pdl.value, !pdl.value) {"tupl_type" = %tupl_type_attr, "byte_tupl_type" = %byte_tupl_type_attr}
    pdl.rewrite %root {
      %byte_tupl_type = pdl.apply_native_rewrite "type_attr_to_type"(%byte_tupl_type_attr : !pdl.attribute) : !pdl.type
      %tupl_type = pdl.apply_native_rewrite "type_attr_to_type"(%tupl_type_attr : !pdl.attribute) : !pdl.type
      %load = pdl.operation "llvm.load"(%tuple : !pdl.value) -> (%tupl_type : !pdl.type)
      %load_result = pdl.result 0 of %load
      %zext = pdl.operation "llvm.zext"(%load_result : !pdl.value) -> (%byte_tupl_type : !pdl.type)
      %zext_result = pdl.result 0 of %zext
      %store = pdl.operation "llvm.store"(%zext_result, %buffer : !pdl.value, !pdl.value)
      pdl.replace %root with %store
    }
  }
  pdl.pattern @LowerFloatArithmetic : benefit(1) {
    %op_type = pdl.type
    pdl.apply_native_constraint "is_float"(%op_type : !pdl.type)
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute
    %root = pdl.operation "mid.arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "mid.float_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerIntArithmetic : benefit(1) {
    %op_type = pdl.type
    pdl.apply_native_constraint "is_int"(%op_type : !pdl.type)
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute
    %root = pdl.operation "mid.arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerFloatAdd : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "ADD"
    %root = pdl.operation "mid.float_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.addf"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerFloatSub : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "SUB"
    %root = pdl.operation "mid.float_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.subf"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerFloatMul : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "MUL"
    %root = pdl.operation "mid.float_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.mulf"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerFloatDiv : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "DIV"
    %root = pdl.operation "mid.float_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.divf"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerIntAdd : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "ADD"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %overflow = pdl.attribute = #arith.overflow<none>
      %replacement = pdl.operation "arith.addi"(%lhs, %rhs : !pdl.value, !pdl.value) {"overflowFlags" = %overflow} -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerIntSub : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "SUB"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.subi"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerIntMul : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "MUL"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.muli"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerIntDiv : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "DIV"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.divsi"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerModulo : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "MOD"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.remsi"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerLShift : benefit(1) {
    %lhs_type = pdl.type
    %rhs_type = pdl.type
    %lhs = pdl.operand : %lhs_type
    %rhs = pdl.operand : %rhs_type
    %op_name_attr = pdl.attribute = "LSHIFT"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%lhs_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.shli"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%lhs_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerRShift : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "RSHIFT"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.shrsi"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerBitAnd : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "bit_and"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.andi"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerBitOr : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "bit_or"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.ori"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerBitXor : benefit(1) {
    %op_type = pdl.type
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute = "bit_xor"
    %root = pdl.operation "mid.int_arithmetic"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%op_type : !pdl.type)
    pdl.rewrite %root {
      %replacement = pdl.operation "arith.xori"(%lhs, %rhs : !pdl.value, !pdl.value) -> (%op_type : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerFloatComparison : benefit(1) {
    %bool = pdl.type : i1
    %op_type = pdl.type
    pdl.apply_native_constraint "is_float"(%op_type : !pdl.type)
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute
    %root = pdl.operation "mid.comparison"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%bool : !pdl.type)
    pdl.rewrite %root {
      %predicate_name = pdl.apply_native_rewrite "map_cmpf"(%op_name_attr : !pdl.attribute) : !pdl.attribute
      %replacement = pdl.operation "arith.cmpf"(%lhs, %rhs : !pdl.value, !pdl.value) {"predicate" = %predicate_name} -> (%bool : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerIntComparison : benefit(1) {
    %bool = pdl.type : i1
    %op_type = pdl.type
    pdl.apply_native_constraint "is_int"(%op_type : !pdl.type)
    %lhs = pdl.operand : %op_type
    %rhs = pdl.operand : %op_type
    %op_name_attr = pdl.attribute
    %root = pdl.operation "mid.comparison"(%lhs, %rhs : !pdl.value, !pdl.value) {"op" = %op_name_attr} -> (%bool : !pdl.type)
    pdl.rewrite %root {
      %predicate_name = pdl.apply_native_rewrite "map_cmpi"(%op_name_attr : !pdl.attribute) : !pdl.attribute
      %replacement = pdl.operation "arith.cmpi"(%lhs, %rhs : !pdl.value, !pdl.value) {"predicate" = %predicate_name} -> (%bool : !pdl.type)
      %result = pdl.result 0 of %replacement
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerUnwrapStruct : benefit(2) {
    %result_type = pdl.type
    pdl.apply_native_constraint "is_struct"(%result_type : !pdl.type)
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand : %ptr_type
    %root = pdl.operation "mid.unwrap"(%operand : !pdl.value) -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %result = pdl.apply_native_rewrite "unwrap_struct"(%root : !pdl.operation) : !pdl.value
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerUnwrapFieldPointer : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand : %ptr_type
    %tbaa = pdl.attribute = [#field_tag]
    %root = pdl.operation "mid.unwrap"(%operand : !pdl.value) {"tbaa" = %tbaa} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.attribute = @field_load
      %segments = pdl.attribute = array<i32: 1, 0>
      %bundles = pdl.attribute = array<i32>
      %load = pdl.operation "placeholder.call"(%operand : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles, "tbaa" = %tbaa} -> (%ptr_type : !pdl.type)
      pdl.replace %root with %load
    }
  }
  pdl.pattern @LowerUnwrapSimple : benefit(1) {
    %result_type = pdl.type
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand : %ptr_type
    %root = pdl.operation "mid.unwrap"(%operand : !pdl.value) -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %load = pdl.operation "llvm.load"(%operand : !pdl.value) -> (%result_type : !pdl.type)
      pdl.apply_native_rewrite "copy_memory_attrs"(%root, %load : !pdl.operation, !pdl.operation)
      %result = pdl.result 0 of %load
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerIntrinsic : benefit(1) {
    %call_name = pdl.attribute
    %i32_type = pdl.type : i32
    %num_args = pdl.attribute
    %args = pdl.operands
    %result_type = pdl.type
    %root = pdl.operation "mid.intrinsic"(%args : !pdl.range<value>) {"call_name" = %call_name, "num_args" = %num_args} -> (%result_type : !pdl.type)
    %zero = pdl.attribute = 0
    
    pdl.rewrite %root {
      %opsegsize = pdl.apply_native_rewrite "array_attr"(%num_args, %zero : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %opbundlesize = pdl.attribute = array<i32>
      %intrinsic = pdl.operation "llvm.call_intrinsic"(%args : !pdl.range<value>) {"intrin" = %call_name, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%result_type : !pdl.type)
      %intrinsic_result = pdl.result 0 of %intrinsic
      pdl.replace %root with (%intrinsic_result : !pdl.value)
    }
  }
  pdl.pattern @LowerTupleGet : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %index = pdl.attribute
    %receiver = pdl.operand
    %result_type = pdl.type
    %tup_type = pdl.attribute
    %elem_type = pdl.attribute
    %root = pdl.operation "mid.tuple_get"(%receiver : !pdl.value) {"tup_typ" = %tup_type, "elem_typ" = %elem_type, "index" = %index} -> (%result_type : !pdl.type)
    %zero = pdl.attribute = 0
    
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %elem_type} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %indices = pdl.apply_native_rewrite "array_attr"(%zero, %index : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %gep = pdl.operation "llvm.getelementptr"(%receiver : !pdl.value) {"elem_type" = %tup_type, "rawConstantIndices" = %indices} -> (%result_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %assign = pdl.operation "mid.assign"(%alloca_result, %gep_result : !pdl.value, !pdl.value) {"typ" = %elem_type}
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerTupleSet : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %index = pdl.attribute
    %receiver = pdl.operand
    %value = pdl.operand
    %tup_type = pdl.attribute
    %elem_type = pdl.attribute
    %root = pdl.operation "mid.tuple_set"(%receiver, %value : !pdl.value, !pdl.value) {"tup_typ" = %tup_type, "elem_typ" = %elem_type, "index" = %index}
    %zero = pdl.attribute = 0
    
    pdl.rewrite %root {
      %indices = pdl.apply_native_rewrite "array_attr"(%zero, %index : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %gep = pdl.operation "llvm.getelementptr"(%receiver : !pdl.value) {"elem_type" = %tup_type, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %assign = pdl.operation "mid.assign"(%gep_result, %value : !pdl.value, !pdl.value) {"typ" = %elem_type}
      pdl.replace %root with %assign
    }
  }
  pdl.pattern @LowerBitVectorGet : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %byte_type = pdl.type : vector<8 x i1>
    %i1_type = pdl.type : i1
    %i32_type = pdl.type : i32
    %i8_type_attr = pdl.attribute = i8
    %i1_type_attr = pdl.attribute = i1
    %byte_index = pdl.attribute
    %bit_index = pdl.attribute
    %receiver = pdl.operand
    %result_type = pdl.type
    %root = pdl.operation "mid.bitvector_get"(%receiver : !pdl.value) {"byte_index" = %byte_index, "bit_index" = %bit_index} -> (%result_type : !pdl.type)
    %zero = pdl.attribute = 0
    
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %i1_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %indices = pdl.apply_native_rewrite "array_attr"(%byte_index : !pdl.attribute) : !pdl.attribute
      %gep = pdl.operation "llvm.getelementptr"(%receiver : !pdl.value) {"elem_type" = %i8_type_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %byte_load = pdl.operation "llvm.load"(%gep_result : !pdl.value) -> (%byte_type : !pdl.type)
      %byte = pdl.result 0 of %byte_load
      %bit_idx_constant = pdl.operation "llvm.mlir.constant" {"value" = %bit_index} -> (%i32_type : !pdl.type)
      %bit_index_result = pdl.result 0 of %bit_idx_constant
      %extract = pdl.operation "llvm.extractelement"(%byte, %bit_index_result : !pdl.value, !pdl.value) -> (%i1_type : !pdl.type)
      %bit = pdl.result 0 of %extract
      %store = pdl.operation "llvm.store"(%bit, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerBitVectorSet : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %byte_type = pdl.type : vector<8 x i1>
    %i1_type = pdl.type : i1
    %i32_type = pdl.type : i32
    %i8_type_attr = pdl.attribute = i8
    %i1_type_attr = pdl.attribute = i1
    %byte_index = pdl.attribute
    %bit_index = pdl.attribute
    %receiver = pdl.operand
    %value = pdl.operand
    %root = pdl.operation "mid.bitvector_set"(%receiver, %value : !pdl.value, !pdl.value) {"byte_index" = %byte_index, "bit_index" = %bit_index}
    %zero = pdl.attribute = 0
    
    pdl.rewrite %root {
      %indices = pdl.apply_native_rewrite "array_attr"(%byte_index : !pdl.attribute) : !pdl.attribute
      %gep = pdl.operation "llvm.getelementptr"(%receiver : !pdl.value) {"elem_type" = %i8_type_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %byte_load = pdl.operation "llvm.load"(%gep_result : !pdl.value) -> (%byte_type : !pdl.type)
      %byte = pdl.result 0 of %byte_load
      %bit_load = pdl.operation "llvm.load"(%value : !pdl.value) -> (%i1_type : !pdl.type)
      %bit = pdl.result 0 of %bit_load
      %bit_idx_constant = pdl.operation "llvm.mlir.constant" {"value" = %bit_index} -> (%i32_type : !pdl.type)
      %bit_index_result = pdl.result 0 of %bit_idx_constant
      %insert = pdl.operation "llvm.insertelement"(%byte, %bit, %bit_index_result : !pdl.value, !pdl.value, !pdl.value) -> (%byte_type : !pdl.type)
      %new_byte = pdl.result 0 of %insert
      %store = pdl.operation "llvm.store"(%new_byte, %gep_result : !pdl.value, !pdl.value)
      pdl.replace %root with %store
    }
  }
  pdl.pattern @LowerMemCpyStruct : benefit(2) {
    %struct_type_attr = pdl.attribute
    pdl.apply_native_constraint "is_struct_attr"(%struct_type_attr : !pdl.attribute)
    %ptr_type = pdl.type : !llvm.ptr
    %source = pdl.operand : %ptr_type
    %dest = pdl.operand : %ptr_type
    %root = pdl.operation "mid.memcpy"(%source, %dest : !pdl.value, !pdl.value) {"type" = %struct_type_attr}
    pdl.rewrite %root {
      pdl.apply_native_rewrite "lower_memcpy_struct"(%root : !pdl.operation)
      pdl.erase %root
    }
  }
  pdl.pattern @LowerMemCpySimple : benefit(1) {
    %type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %source = pdl.operand : %ptr_type
    %dest = pdl.operand : %ptr_type
    %root = pdl.operation "mid.memcpy"(%source, %dest : !pdl.value, !pdl.value) {"type" = %type_attr}
    pdl.rewrite %root {
      %type = pdl.apply_native_rewrite "type_attr_to_type"(%type_attr : !pdl.attribute) : !pdl.type
      %load = pdl.operation "llvm.load"(%source : !pdl.value) {"type" = %type_attr} -> (%type : !pdl.type)
      %load_result = pdl.result 0 of %load
      %store = pdl.operation "llvm.store"(%load_result, %dest : !pdl.value, !pdl.value)
      pdl.apply_native_rewrite "copy_memory_attrs"(%root, %load : !pdl.operation, !pdl.operation)
      pdl.apply_native_rewrite "copy_memory_attrs"(%root, %store : !pdl.operation, !pdl.operation)
      pdl.replace %root with %store
    }
  }
  pdl.pattern @LowerAssignEmptyArray : benefit(3) {
    %target = pdl.operand
    %value = pdl.operand
    %type_attr = pdl.attribute
    pdl.apply_native_constraint "is_empty_llvm_array"(%type_attr : !pdl.attribute)
    %root = pdl.operation "mid.assign"(%target, %value : !pdl.value, !pdl.value) {"typ" = %type_attr}
    pdl.rewrite %root {
      pdl.erase %root
    }
  }
  pdl.pattern @LowerAssignArray : benefit(2) {
    %target = pdl.operand
    %value = pdl.operand
    %type_attr = pdl.attribute
    pdl.apply_native_constraint "is_llvm_array_attr"(%type_attr : !pdl.attribute)
    %root = pdl.operation "mid.assign"(%target, %value : !pdl.value, !pdl.value) {"typ" = %type_attr}
    pdl.rewrite %root {
      %one = pdl.attribute = 1
      %vector = pdl.apply_native_rewrite "array_to_vector"(%type_attr : !pdl.attribute) : !pdl.type
      %load = pdl.operation "llvm.load"(%value : !pdl.value) {"alignment" = %one} -> (%vector : !pdl.type)
      %load_result = pdl.result 0 of %load
      %store = pdl.operation "llvm.store"(%load_result, %target : !pdl.value, !pdl.value) {"alignment" = %one}
      pdl.apply_native_rewrite "copy_memory_attrs"(%root, %load : !pdl.operation, !pdl.operation)
      pdl.apply_native_rewrite "copy_memory_attrs"(%root, %store : !pdl.operation, !pdl.operation)
      pdl.replace %root with %store
    }
  }
  pdl.pattern @LowerAssignSimple : benefit(1) {
    %target = pdl.operand
    %value = pdl.operand
    %type_attr = pdl.attribute
    %root = pdl.operation "mid.assign"(%target, %value : !pdl.value, !pdl.value) {"typ" = %type_attr}
    pdl.rewrite %root {
      %memcpy = pdl.operation "mid.memcpy"(%value, %target : !pdl.value, !pdl.value) {"type" = %type_attr}
      pdl.apply_native_rewrite "copy_memory_attrs"(%root, %memcpy : !pdl.operation, !pdl.operation)
      pdl.replace %root with %memcpy
    }
  }
  pdl.pattern @LowerMalloc : benefit(1) {
    %type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %i64_type = pdl.type : i64
    %root = pdl.operation "mid.malloc" {"typ" = %type_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %malloc_size = pdl.operation "mid.type_size" {"typ" = %type_attr} -> (%i64_type : !pdl.type)
      %malloc_size_result = pdl.result 0 of %malloc_size
      %callee = pdl.attribute = @bump_malloc
      %opsegsize = pdl.attribute = array<i32: 1, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%malloc_size_result : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%ptr_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerMallocRegion : benefit(2) {
    %type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %i64_type = pdl.type : i64
    %region = pdl.operand : %ptr_type
    %root = pdl.operation "mid.malloc"(%region : !pdl.value) {"typ" = %type_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %malloc_size = pdl.operation "mid.type_size" {"typ" = %type_attr} -> (%i64_type : !pdl.type)
      %malloc_size_result = pdl.result 0 of %malloc_size
      %callee = pdl.attribute = @Allocate
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%region, %malloc_size_result : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%ptr_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      pdl.replace %root with (%call_result : !pdl.value)
    }
  }
  pdl.pattern @LowerFree : benefit(1) {
    %ptr = pdl.operand
    %root = pdl.operation "mid.free"(%ptr : !pdl.value)
    pdl.rewrite %root {
      %callee = pdl.attribute = @free
      %opsegsize = pdl.attribute = array<i32: 1, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%ptr : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize}
      pdl.replace %root with %call
    }
  }
  pdl.pattern @ViewOffset : benefit (1) {
    %to_typ = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %i32_type = pdl.type : i32
    %vptr_result = pdl.operand
    %root = pdl.operation "layout.offset"(%vptr_result : !pdl.value) {"owner" = %to_typ} -> (%i32_type : !pdl.type)
    pdl.rewrite %root {
      %symbol = pdl.apply_native_rewrite "string_to_symbol"(%to_typ: !pdl.attribute) : !pdl.attribute
      %addr_of = pdl.operation "mid.addr_of" {"global_name" = %symbol} -> (%ptr_type : !pdl.type)
      %addr_of_result = pdl.result 0 of %addr_of
      %callee = pdl.attribute = @get_offset
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%vptr_result, %addr_of_result : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%i32_type : !pdl.type)
      pdl.replace %root with %call
    }
  }
  pdl.pattern @FieldEntry : benefit(1) {
    %owner = pdl.attribute
    %slot = pdl.attribute
    %ptr = pdl.type : !llvm.ptr
    %vt = pdl.operand
    %op = pdl.operation "layout.field_entry"(%vt : !pdl.value) {"owner" = %owner, "offset" = %slot} -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %i64 = pdl.type : i64
      %symbol = pdl.apply_native_rewrite "string_to_symbol"(%owner : !pdl.attribute) : !pdl.attribute
      %global = pdl.operation "mid.addr_of" {"global_name" = %symbol} -> (%ptr : !pdl.type)
      %target = pdl.result 0 of %global
      %constant = pdl.operation "llvm.mlir.constant" {"value" = %slot} -> (%i64 : !pdl.type)
      %index = pdl.result 0 of %constant
      %callee = pdl.attribute = @field_entry
      %segments = pdl.attribute = array<i32: 3, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%vt, %target, %index : !pdl.value, !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%ptr : !pdl.type)
      pdl.replace %op with %call
    }
  }
  pdl.pattern @LowerSetOffset : benefit (1) {
    %to_typ = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %i32_type = pdl.type : i32
    %fat_ptr = pdl.operand
    %root = pdl.operation "mid.set_offset"(%fat_ptr : !pdl.value) {"to_typ" = %to_typ}
    pdl.rewrite %root {
      %vptr = pdl.operation "llvm.load"(%fat_ptr : !pdl.value) -> (%ptr_type : !pdl.type)
      %vptr_result = pdl.result 0 of %vptr
      %call = pdl.operation "layout.offset"(%vptr_result : !pdl.value) {"owner" = %to_typ} -> (%i32_type : !pdl.type)
      %offset = pdl.result 0 of %call
      %indices = pdl.attribute = array<i32: 0, 3>
      %fat_base_attr = pdl.attribute = !llvm.struct<(ptr, ptr, i64, i32, i32)>
      %destination = pdl.operation "llvm.getelementptr"(%fat_ptr : !pdl.value) {"elem_type" = %fat_base_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %destination_result = pdl.result 0 of %destination
      %store = pdl.operation "llvm.store"(%offset, %destination_result : !pdl.value, !pdl.value)
      pdl.replace %root with %store
    }
  }
  pdl.pattern @LowerSetOffsetAny : benefit (2) {
    %to_typ = pdl.attribute = "any_typ"
    %ptr_type = pdl.type : !llvm.ptr
    %fat_ptr = pdl.operand
    %root = pdl.operation "mid.set_offset"(%fat_ptr : !pdl.value) {"to_typ" = %to_typ}
    pdl.rewrite %root {
      pdl.erase %root
    }
  }
  pdl.pattern @LowerRefer : benefit (1) {
    %typ_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %value = pdl.operand
    %root = pdl.operation "mid.refer"(%value : !pdl.value) {"typ" = %typ_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %memcpy = pdl.operation "mid.memcpy"(%value, %alloca_result : !pdl.value, !pdl.value) {"type" = %typ_attr}
      %sixteen = pdl.attribute = 16
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerIntToFloat : benefit(1) {
    %f64_type = pdl.type : f64
    %ptr_type = pdl.type : !llvm.ptr
    %f64_type_attr = pdl.attribute = f64
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %from_typ_name = pdl.attribute
    %root = pdl.operation "mid.int_to_float"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %from_typ = pdl.apply_native_rewrite "type_attr_to_type"(%from_typ_attr : !pdl.attribute) : !pdl.type
      %alloca = pdl.operation "mid.alloc" {"typ" = %f64_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %unwrapped = pdl.operation "mid.unwrap"(%operand : !pdl.value) -> (%from_typ : !pdl.type)
      %unwrapped_result = pdl.result 0 of %unwrapped
      %cast = pdl.operation "arith.sitofp"(%unwrapped_result : !pdl.value) -> (%f64_type : !pdl.type)
      %cast_result = pdl.result 0 of %cast
      %store = pdl.operation "llvm.store"(%cast_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerWidenInt : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %from_typ_name = pdl.attribute
    %root = pdl.operation "mid.widen_int"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %from_typ = pdl.apply_native_rewrite "type_attr_to_type"(%from_typ_attr : !pdl.attribute) : !pdl.type
      %to_typ = pdl.apply_native_rewrite "type_attr_to_type"(%to_typ_attr : !pdl.attribute) : !pdl.type
      %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %unwrapped = pdl.operation "mid.unwrap"(%operand : !pdl.value) -> (%from_typ : !pdl.type)
      %unwrapped_result = pdl.result 0 of %unwrapped
      %extended = pdl.operation "arith.extsi"(%unwrapped_result : !pdl.value) -> (%to_typ : !pdl.type)
      %extended_result = pdl.result 0 of %extended
      %store = pdl.operation "llvm.store"(%extended_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerTruncateInt : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %from_typ_name = pdl.attribute
    %root = pdl.operation "mid.truncate_int"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %from_typ = pdl.apply_native_rewrite "type_attr_to_type"(%from_typ_attr : !pdl.attribute) : !pdl.type
      %to_typ = pdl.apply_native_rewrite "type_attr_to_type"(%to_typ_attr : !pdl.attribute) : !pdl.type
      %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %unwrapped = pdl.operation "mid.unwrap"(%operand : !pdl.value) -> (%from_typ : !pdl.type)
      %unwrapped_result = pdl.result 0 of %unwrapped
      %truncated = pdl.operation "arith.trunci"(%unwrapped_result : !pdl.value) -> (%to_typ : !pdl.type)
      %truncated_result = pdl.result 0 of %truncated
      %store = pdl.operation "llvm.store"(%truncated_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerReUnionize : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %from_typ_name = pdl.attribute
    %root = pdl.operation "mid.reunionize"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %smaller = pdl.apply_native_rewrite "smaller_type"(%from_typ_attr, %to_typ_attr : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %memcpy = pdl.operation "mid.memcpy"(%operand, %alloca_result : !pdl.value, !pdl.value) {"type" = %smaller}
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerCreateBufferDynamicRegion : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %i64_type = pdl.type : i64
    %size = pdl.operand : %ptr_type
    %type_size = pdl.operand : %i64_type
    %region_arg = pdl.operand : %ptr_type
    %region = pdl.attribute
    %root = pdl.operation "mid.create_buffer_dynamic"(%size, %type_size, %region_arg : !pdl.value, !pdl.value, !pdl.value) {"region_id" = %region} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %load = pdl.operation "llvm.load"(%size : !pdl.value) -> (%i64_type : !pdl.type)
      %load_result = pdl.result 0 of %load
      %ptr_type_attr = pdl.attribute = !llvm.ptr
      %alloca = pdl.operation "mid.alloc" {"typ" = %ptr_type_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %malloc_size = pdl.operation "arith.muli"(%load_result, %type_size : !pdl.value, !pdl.value) -> (%i64_type : !pdl.type)
      %malloc_size_result = pdl.result 0 of %malloc_size
      %eight_attr = pdl.attribute = 8 : i64
      %eight_op = pdl.operation "arith.constant" {"value" = %eight_attr} -> (%i64_type : !pdl.type)
      %eight = pdl.result 0 of %eight_op
      %total_op = pdl.operation "arith.addi"(%malloc_size_result, %eight : !pdl.value, !pdl.value) -> (%i64_type : !pdl.type)
      %total = pdl.result 0 of %total_op
      %callee = pdl.attribute = @Allocate
      %opsegsize = pdl.attribute = array<i32: 2, 0>
      %opbundlesize = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%region_arg, %total : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize} -> (%ptr_type : !pdl.type)
      %call_result = pdl.result 0 of %call
      %header_tag = pdl.attribute = [#buffer_header_tag]
      %header = pdl.operation "llvm.store"(%region_arg, %call_result : !pdl.value, !pdl.value) {"tbaa" = %header_tag}
      %byte_type = pdl.attribute = i8
      %offset = pdl.attribute = array<i32: 8>
      %payload_op = pdl.operation "llvm.getelementptr"(%call_result : !pdl.value) {"elem_type" = %byte_type, "rawConstantIndices" = %offset} -> (%ptr_type : !pdl.type)
      %payload = pdl.result 0 of %payload_op
      %store = pdl.operation "llvm.store"(%payload, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerToFatPtr : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %from_typ_name = pdl.attribute
    %unit = pdl.attribute = unit
    %root = pdl.operation "mid.to_fat_ptr"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %smaller = pdl.apply_native_rewrite "smaller_type"(%from_typ_attr, %to_typ_attr : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %memcpy = pdl.operation "mid.memcpy"(%operand, %alloca_result : !pdl.value, !pdl.value) {"type" = %smaller}
      %set_offset = pdl.operation "mid.set_offset"(%alloca_result : !pdl.value) {"to_typ" = %to_typ_name}
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  // The native tuple type includes padding and can be a vector. Its allocated
  // size is a constant for LLVM, even in a separately compiled caller.
  pdl.pattern @UnboxTuple : benefit(4) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %box = pdl.operand : %ptr
    %tuple = pdl.attribute = "tuple_typ"
    %typ = pdl.attribute
    %root = pdl.operation "mid.unbox"(%box : !pdl.value) {"to_typ_name" = %tuple, "to_typ" = %typ} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %measure = pdl.operation "mid.type_size" {"typ" = %typ} -> (%i64 : !pdl.type)
      %bytes = pdl.result 0 of %measure
      %fn = pdl.attribute = @TupleData
      %args = pdl.attribute = array<i32: 2, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%box, %bytes : !pdl.value, !pdl.value) {"callee" = %fn, "operandSegmentSizes" = %args, "op_bundle_sizes" = %bundles} -> (%ptr : !pdl.type)
      %data = pdl.result 0 of %call
      %alloc = pdl.operation "mid.alloc" {"typ" = %typ} -> (%ptr : !pdl.type)
      %result = pdl.result 0 of %alloc
      %volatile = pdl.attribute = false
      %copy = pdl.operation "llvm.intr.memcpy"(%result, %data, %bytes : !pdl.value, !pdl.value, !pdl.value) {"isVolatile" = %volatile}
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerUnbox : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %to_typ_size = pdl.attribute
    %onetwentyeight = pdl.attribute = 128
    pdl.apply_native_constraint "greater_than"(%to_typ_size, %onetwentyeight : !pdl.attribute, !pdl.attribute)
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %from_typ_name = pdl.attribute
    %root = pdl.operation "mid.unbox"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name, "to_typ_size" = %to_typ_size} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %indices = pdl.attribute = array<i32: 0, 1>
      %data_ptr_ptr = pdl.operation "llvm.getelementptr"(%operand : !pdl.value) {"elem_type" = %from_typ_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %data_ptr_ptr_result = pdl.result 0 of %data_ptr_ptr
      %data_ptr = pdl.operation "llvm.load"(%data_ptr_ptr_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %data_ptr_result = pdl.result 0 of %data_ptr
      %memcpy = pdl.operation "mid.memcpy"(%data_ptr_result, %alloca_result : !pdl.value, !pdl.value) {"type" = %to_typ_attr}
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerUnboxSmall : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %to_typ_size = pdl.attribute
    %from_typ_name = pdl.attribute
    %root = pdl.operation "mid.unbox"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name, "to_typ_size" = %to_typ_size} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %indices = pdl.attribute = array<i32: 0, 1>
      %gep = pdl.operation "llvm.getelementptr"(%operand : !pdl.value) {"elem_type" = %from_typ_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %memcpy = pdl.operation "mid.memcpy"(%gep_result, %alloca_result : !pdl.value, !pdl.value) {"type" = %to_typ_attr}
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerPrelude : benefit(1) {
    %root = pdl.operation "mid.prelude"
    pdl.rewrite %root {
      %printf_decl = pdl.operation "mid.printf_decl"
      %i32_string_name = pdl.attribute = "i32_string"
      %i64_string_name = pdl.attribute = "i64_string"
      %float_string_name = pdl.attribute = "float_string"
      %string_string_name = pdl.attribute = "string_string"
      %i32_string = pdl.attribute = "%d\0A\00"
      %i64_string = pdl.attribute = "%lld\0A\00"
      %float_string = pdl.attribute = "%f\0A\00"
      %string_string = pdl.attribute = "%s\0A\00"
      %i32_string_type = pdl.attribute = !llvm.array<4 x i8>
      %i64_string_type = pdl.attribute = !llvm.array<6 x i8>
      %i32_string_glob = pdl.operation "mid.globalstr" {"value" = %i32_string, "sym_name" = %i32_string_name, "str_type" = %i32_string_type}
      %i64_string_glob = pdl.operation "mid.globalstr" {"value" = %i64_string, "sym_name" = %i64_string_name, "str_type" = %i64_string_type}
      %float_string_glob = pdl.operation "mid.globalstr" {"value" = %float_string, "sym_name" = %float_string_name, "str_type" = %i32_string_type}
      %string_string_glob = pdl.operation "mid.globalstr" {"value" = %string_string, "sym_name" = %string_string_name, "str_type" = %i32_string_type}
      %utils_api = pdl.operation "mid.utils_api"
      pdl.replace %root with %printf_decl
    }
  }
  pdl.pattern @LowerParameterizationsArray : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %ptr_type_attr = pdl.attribute = !llvm.ptr
    %parameterizations = pdl.operands
    %root = pdl.operation "mid.parameterizations_array"(%parameterizations : !pdl.range<value>) -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %num_operands = pdl.apply_native_rewrite "count_elements"(%parameterizations : !pdl.range<value>) : !pdl.attribute
      %eight = pdl.attribute = 8
      %num_bytes = pdl.apply_native_rewrite "multiply"(%num_operands, %eight : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %ary_type = pdl.apply_native_rewrite "array_from_size_and_type"(%num_operands, %ptr_type : !pdl.attribute, !pdl.type) : !pdl.type
      %ary_type_attr = pdl.apply_native_rewrite "type_to_type_attr"(%ary_type : !pdl.type) : !pdl.attribute
      %ary = pdl.operation "mid.alloc" {"typ" = %ary_type_attr} -> (%ptr_type : !pdl.type)
      %ary_result = pdl.result 0 of %ary
      %store_attrs = pdl.attribute = {}
      pdl.apply_native_rewrite "store_operands_in_container"(%root, %ary_type_attr, %ary_result, %store_attrs : !pdl.operation, !pdl.attribute, !pdl.value, !pdl.attribute)
      // %invariant = pdl.operation "mid.invariant"(%ary_result : !pdl.value) {"num_bytes" = %num_bytes} -> (%ptr_type : !pdl.type)
      pdl.replace %root with (%ary_result : !pdl.value)
    }
  }

  pdl.pattern @LowerSelfCall : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %ptr_attr = pdl.attribute = !llvm.ptr
    %i32 = pdl.type : i32
    %argument_type = pdl.type
    %result_type = pdl.type
    %vptr = pdl.operand : %ptr
    %argument = pdl.operand : %argument_type
    %bound = pdl.attribute
    %offset = pdl.attribute
    %root = pdl.operation "mid.self_call"(%vptr, %argument : !pdl.value, !pdl.value) {"bound" = %bound, "offset" = %offset} -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %symbol = pdl.apply_native_rewrite "string_to_symbol"(%bound : !pdl.attribute) : !pdl.attribute
      %address = pdl.operation "mid.addr_of" {"global_name" = %symbol} -> (%ptr : !pdl.type)
      %base = pdl.result 0 of %address
      %get_offset = pdl.attribute = @get_offset
      %segments = pdl.attribute = array<i32: 2, 0>
      %bundles = pdl.attribute = array<i32>
      %adjustment = pdl.operation "placeholder.call"(%vptr, %base : !pdl.value, !pdl.value) {"callee" = %get_offset, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%i32 : !pdl.type)
      %start = pdl.result 0 of %adjustment
      %constant = pdl.operation "llvm.mlir.constant" {"value" = %offset} -> (%i32 : !pdl.type)
      %index = pdl.result 0 of %constant
      %sum = pdl.operation "llvm.add"(%start, %index : !pdl.value, !pdl.value) -> (%i32 : !pdl.type)
      %position = pdl.result 0 of %sum
      %dynamic = pdl.attribute = array<i32: -2147483648>
      %slot = pdl.operation "llvm.getelementptr"(%vptr, %position : !pdl.value, !pdl.value) {"elem_type" = %ptr_attr, "rawConstantIndices" = %dynamic} -> (%ptr : !pdl.type)
      %slot_value = pdl.result 0 of %slot
      %load = pdl.operation "llvm.load"(%slot_value : !pdl.value) -> (%ptr : !pdl.type)
      %function = pdl.result 0 of %load
      %call = pdl.operation "llvm.call"(%function, %argument : !pdl.value, !pdl.value) {"operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%result_type : !pdl.type)
      pdl.replace %root with %call
    }
  }

  pdl.pattern @LowerClassParameters : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %ptr_attr = pdl.attribute = !llvm.ptr
    %descriptor = pdl.operand
    %one = pdl.attribute = array<i32: 1>
    %root = pdl.operation "mid.class_parameters"(%descriptor : !pdl.value) -> (%ptr, %ptr : !pdl.type, !pdl.type)
    pdl.rewrite %root {
      %parameters = pdl.operation "llvm.getelementptr"(%descriptor : !pdl.value) {"elem_type" = %ptr_attr, "rawConstantIndices" = %one} -> (%ptr : !pdl.type)
      %values = pdl.result 0 of %parameters
      %null = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      %bound = pdl.result 0 of %null
      pdl.replace %root with (%values, %bound : !pdl.value, !pdl.value)
    }
  }

  pdl.pattern @LowerClassParametersArray : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %ptr_attr = pdl.attribute = !llvm.ptr
    %i32 = pdl.type : i32
    %values = pdl.operands
    %dynamic = pdl.attribute = array<i32: -2147483648>
    %root = pdl.operation "mid.class_parameters_array"(%values : !pdl.range<value>) -> (%ptr, %ptr : !pdl.type, !pdl.type)
    pdl.rewrite %root {
      %storage = pdl.operation "mid.parameterizations_array"(%values : !pdl.range<value>) -> (%ptr : !pdl.type)
      %parameters = pdl.result 0 of %storage
      %count = pdl.apply_native_rewrite "count_elements"(%values : !pdl.range<value>) : !pdl.attribute
      %position = pdl.operation "llvm.mlir.constant" {"value" = %count} -> (%i32 : !pdl.type)
      %offset = pdl.result 0 of %position
      %end = pdl.operation "llvm.getelementptr"(%parameters, %offset : !pdl.value, !pdl.value) {"elem_type" = %ptr_attr, "rawConstantIndices" = %dynamic} -> (%ptr : !pdl.type)
      %bound = pdl.result 0 of %end
      pdl.replace %root with (%parameters, %bound : !pdl.value, !pdl.value)
    }
  }

  pdl.pattern @LowerClassContext : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %arguments = pdl.operand
    %parameters = pdl.operand
    %bound = pdl.operand
    %called_type = pdl.operand
    %root = pdl.operation "mid.class_context"(%arguments, %parameters, %bound, %called_type : !pdl.value, !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %context = pdl.operation "mid.parameterizations_array"(%arguments, %parameters, %bound, %called_type : !pdl.value, !pdl.value, !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %context
    }
  }

  // Keep descriptor pointers scalar until specialization: LLVM cannot fold a vector load spanning relocatable array elements.
  // Single-thread unordered loads still fold and lower to ordinary loads, without fences.
  pdl.pattern @LowerTypeLoad : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %address = pdl.operand
    %root = pdl.operation "mid.type_load"(%address : !pdl.value) -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %unordered = pdl.attribute = 1 : i64
      %singlethread = pdl.attribute = "singlethread"
      %align = pdl.attribute = 8 : i64
      %value = pdl.operation "llvm.load"(%address : !pdl.value) {"ordering" = %unordered, "syncscope" = %singlethread, "alignment" = %align} -> (%ptr : !pdl.type)
      pdl.replace %root with %value
    }
  }

  pdl.pattern @LowerContextPart : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %ptr_attr = pdl.attribute = !llvm.ptr
    %i32 = pdl.type : i32
    %context = pdl.operand
    %index = pdl.attribute
    %dynamic = pdl.attribute = array<i32: -2147483648>
    %root = pdl.operation "mid.context_part"(%context : !pdl.value) {"index" = %index} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %position = pdl.operation "llvm.mlir.constant" {"value" = %index} -> (%i32 : !pdl.type)
      %offset = pdl.result 0 of %position
      %address = pdl.operation "llvm.getelementptr"(%context, %offset : !pdl.value, !pdl.value) {"elem_type" = %ptr_attr, "rawConstantIndices" = %dynamic} -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %address
      %value = pdl.operation "llvm.load"(%slot : !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %root with %value
    }
  }

  pdl.pattern @LowerParameterizationIndexation : benefit(1) {
    %result_type = pdl.type
    %operand = pdl.operand
    %indices = pdl.attribute
    %root = pdl.operation "mid.parameterization_indexation"(%operand : !pdl.value) {"indices" = %indices} -> (%result_type : !pdl.type)
    pdl.rewrite %root {
      %result = pdl.apply_native_rewrite "lower_parameterization_indexation"(%root : !pdl.operation) : !pdl.value
      pdl.replace %root with (%result : !pdl.value)
    }
  }
  pdl.pattern @LowerCreateTuple : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %values = pdl.operands
    %typ_attr = pdl.attribute
    %root = pdl.operation "mid.create_tuple"(%values : !pdl.range<value>) {"typ" = %typ_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %store_attrs = pdl.attribute = {}
      pdl.apply_native_rewrite "store_operands_in_container"(%root, %typ_attr, %alloca_result, %store_attrs : !pdl.operation, !pdl.attribute, !pdl.value, !pdl.attribute)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerCreateVector : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %values = pdl.operands
    %typ_attr = pdl.attribute
    %root = pdl.operation "mid.create_vector"(%values : !pdl.range<value>) {"typ" = %typ_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %vec_type = pdl.apply_native_rewrite "type_attr_to_type"(%typ_attr : !pdl.attribute) : !pdl.type
      %alloca = pdl.operation "mid.alloc" {"typ" = %typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %vec = pdl.operation "vector.from_elements"(%values : !pdl.range<value>) -> (%vec_type : !pdl.type)
      %vec_result = pdl.result 0 of %vec
      %store = pdl.operation "llvm.store"(%vec_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerSplat : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %value = pdl.operand
    %tup_typ_attr = pdl.attribute
    %val_typ_attr = pdl.attribute
    %lanes_attr = pdl.attribute
    %root = pdl.operation "mid.splat"(%value : !pdl.value) {"tup_typ" = %tup_typ_attr, "lanes" = %lanes_attr, "val_typ" = %val_typ_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %tup_typ = pdl.apply_native_rewrite "type_attr_to_type"(%tup_typ_attr : !pdl.attribute) : !pdl.type
      %val_typ = pdl.apply_native_rewrite "type_attr_to_type"(%val_typ_attr : !pdl.attribute) : !pdl.type
      %alloca = pdl.operation "mid.alloc" {"typ" = %tup_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %load = pdl.operation "llvm.load"(%value : !pdl.value) -> (%val_typ : !pdl.type)
      %load_result = pdl.result 0 of %load
      %splat = pdl.operation "vector.broadcast"(%load_result : !pdl.value) -> (%tup_typ : !pdl.type)
      %splat_result = pdl.result 0 of %splat
      %store = pdl.operation "llvm.store"(%splat_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerRamp : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %value = pdl.operand
    %tup_typ_attr = pdl.attribute
    %val_typ_attr = pdl.attribute
    %lanes_attr = pdl.attribute
    %step_vec = pdl.attribute
    %root = pdl.operation "mid.ramp"(%value : !pdl.value) {"tup_typ" = %tup_typ_attr, "lanes" = %lanes_attr, "val_typ" = %val_typ_attr, "step_vec" = %step_vec} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %tup_typ = pdl.apply_native_rewrite "type_attr_to_type"(%tup_typ_attr : !pdl.attribute) : !pdl.type
      %val_typ = pdl.apply_native_rewrite "type_attr_to_type"(%val_typ_attr : !pdl.attribute) : !pdl.type
      %alloca = pdl.operation "mid.alloc" {"typ" = %tup_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %load = pdl.operation "llvm.load"(%value : !pdl.value) -> (%val_typ : !pdl.type)
      %load_result = pdl.result 0 of %load
      %step = pdl.operation "llvm.mlir.constant" {"value" = %step_vec} -> (%tup_typ : !pdl.type)
      %step_result = pdl.result 0 of %step
      %splat = pdl.operation "vector.broadcast"(%load_result : !pdl.value) -> (%tup_typ : !pdl.type)
      %splat_result = pdl.result 0 of %splat
      %add = pdl.operation "arith.addi"(%step_result, %splat_result : !pdl.value, !pdl.value) -> (%tup_typ : !pdl.type)
      %add_result = pdl.result 0 of %add
      %store = pdl.operation "llvm.store"(%add_result, %alloca_result : !pdl.value, !pdl.value)
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerPlaceIntoBuffer : benefit(1) {
    // Match the operands and types
    %ptr_type = pdl.type : !llvm.ptr
    %ptr_type_attr = pdl.attribute = !llvm.ptr
    %fat_ptr = pdl.operand : %ptr_type
    %buf = pdl.operand : %ptr_type
    %fat_base_type = pdl.type : !llvm.struct<(ptr, ptr, i64, i32, i32)>
    %fat_base_attr = pdl.attribute = !llvm.struct<(ptr, ptr, i64, i32, i32)>
    %i32_type = pdl.type : i32
    %i64_type = pdl.type : i64
    
    // Match the original operation
    %root = pdl.operation "mid.place_into_buffer"(%fat_ptr, %buf : !pdl.value, !pdl.value)
    
    pdl.rewrite %root {
        // Extract individual components from fat pointer
        %indices_offset = pdl.attribute = array<i32: 0, 3>
        %offset_ptr = pdl.operation "llvm.getelementptr"(%fat_ptr : !pdl.value) {"elem_type" = %fat_base_attr, "rawConstantIndices" = %indices_offset} -> (%ptr_type : !pdl.type)
        %offset_ptr_result = pdl.result 0 of %offset_ptr
        %offset = pdl.operation "llvm.load"(%offset_ptr_result : !pdl.value) -> (%i32_type : !pdl.type)
        %offset_result = pdl.result 0 of %offset

        // Create constant for comparison
        %minus_one = pdl.attribute = -1
        %ones = pdl.operation "llvm.mlir.constant" {"value" = %minus_one} -> (%i32_type : !pdl.type)
        %ones_result = pdl.result 0 of %ones

        // Compare offset with -1
        %eq_string = pdl.attribute = "EQ"
        %predicate = pdl.apply_native_rewrite "map_cmpi"(%eq_string : !pdl.attribute) : !pdl.attribute
        %eq = pdl.operation "arith.cmpi"(%ones_result, %offset_result : !pdl.value, !pdl.value) {"predicate" = %predicate} -> (%i32_type : !pdl.type)
        %eq_result = pdl.result 0 of %eq

        // Get data pointer components
        %indices_data = pdl.attribute = array<i32: 0, 1>
        %data_ptr_ptr = pdl.operation "llvm.getelementptr"(%fat_ptr : !pdl.value) {"elem_type" = %fat_base_attr, "rawConstantIndices" = %indices_data} -> (%ptr_type : !pdl.type)
        %data_ptr_ptr_result = pdl.result 0 of %data_ptr_ptr
        %data_ptr_if_boxed = pdl.operation "llvm.load"(%data_ptr_ptr_result : !pdl.value) -> (%ptr_type : !pdl.type)
        %data_ptr_if_boxed_result = pdl.result 0 of %data_ptr_if_boxed

        // Select data pointer based on condition
        %data_ptr = pdl.operation "arith.select"(%eq_result, %data_ptr_ptr_result, %data_ptr_if_boxed_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
        %data_ptr_result = pdl.result 0 of %data_ptr

        // Get vtable pointer and data size
        %vptr = pdl.operation "llvm.load"(%fat_ptr : !pdl.value) -> (%ptr_type : !pdl.type)
        %vptr_result = pdl.result 0 of %vptr
        %data_size_indices = pdl.attribute = array<i32: 6>
        %data_size_ptr = pdl.operation "llvm.getelementptr"(%vptr_result : !pdl.value) {"elem_type" = %ptr_type_attr, "rawConstantIndices" = %data_size_indices} -> (%ptr_type : !pdl.type)
        %data_size_ptr_result = pdl.result 0 of %data_size_ptr
        %data_size = pdl.operation "llvm.load"(%data_size_ptr_result : !pdl.value) -> (%i64_type : !pdl.type)
        %data_size_result = pdl.result 0 of %data_size

        // Set up and perform memcpy
        %false = pdl.attribute = 0
        %false_const = pdl.operation "llvm.mlir.constant" {"value" = %false} -> (%i32_type : !pdl.type)
        %false_const_result = pdl.result 0 of %false_const
        
        %intrin = pdl.attribute = "llvm.memcpy.inline.p0.p0.i64"
        %opsegsize = pdl.attribute = array<i32: 4, 0>
        %opbundlesize = pdl.attribute = array<i32>
        %memcpy = pdl.operation "llvm.call_intrinsic"(%buf, %data_ptr_result, %data_size_result, %false_const_result : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"intrin" = %intrin, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize}

        pdl.replace %root with %memcpy
    }
  }
  pdl.pattern @LowerNarrowWithRegion : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %from_typ_name = pdl.attribute
    %root = pdl.operation "mid.narrow"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
    pdl.apply_native_constraint "has_region"(%root : !pdl.operation)
    pdl.rewrite %root {
      %reg_last_val = pdl.apply_native_rewrite "inline_region_before"(%root : !pdl.operation) : !pdl.value
      %replacement = pdl.operation "mid.narrow"(%reg_last_val : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
      pdl.replace %root with %replacement
    }
  }
  pdl.pattern @LowerNarrow : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand
    %to_typ_attr = pdl.attribute
    %from_typ_attr = pdl.attribute
    %to_typ_name = pdl.attribute
    %from_typ_name = pdl.attribute
    %root = pdl.operation "mid.narrow"(%operand : !pdl.value) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
      %alloca_result = pdl.result 0 of %alloca
      %indices = pdl.attribute = array<i32: 0, 1>
      %gep = pdl.operation "llvm.getelementptr"(%operand : !pdl.value) {"elem_type" = %from_typ_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
      %gep_result = pdl.result 0 of %gep
      %memcpy = pdl.operation "mid.memcpy"(%gep_result, %alloca_result : !pdl.value, !pdl.value) {"type" = %to_typ_attr}
      pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerFPtrCallWithResult : benefit(2) {
    %fptr = pdl.operand
    %arg_types = pdl.types
    %args = pdl.operands : %arg_types
    %return_type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.fptr_call"(%fptr, %args : !pdl.value, !pdl.range<value>) {"ret_type" = %return_type_attr} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %return_type = pdl.apply_native_rewrite "type_attr_to_type"(%return_type_attr : !pdl.attribute) : !pdl.type
      %output_types = pdl.range %return_type : !pdl.type
      %ftype = pdl.apply_native_rewrite "function_type"(%arg_types, %output_types : !pdl.range<type>, !pdl.range<type>) : !pdl.type
      %laundered = pdl.operation "builtin.unrealized_conversion_cast"(%fptr : !pdl.value) -> (%ftype : !pdl.type)
      %laundered_result = pdl.result 0 of %laundered
      %call_indirect = pdl.operation "func.call_indirect"(%laundered_result, %args : !pdl.value, !pdl.range<value>) -> (%return_type : !pdl.type)
      %call_result = pdl.result 0 of %call_indirect
      %wrap = pdl.operation "mid.wrap"(%call_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %wrap_result = pdl.result 0 of %wrap
      pdl.replace %root with (%wrap_result : !pdl.value)
    }
  }
  pdl.pattern @LowerFPtrCall : benefit(1) {
    %fptr = pdl.operand
    %arg_types = pdl.types
    %args = pdl.operands : %arg_types
    %ptr_type = pdl.type : !llvm.ptr
    %return_type_attr = pdl.attribute
    %root = pdl.operation "mid.fptr_call"(%fptr, %args : !pdl.value, !pdl.range<value>) {"ret_type" = %return_type_attr}
    pdl.rewrite %root {
      %empty_range = pdl.range : !pdl.range<type>
      %ftype = pdl.apply_native_rewrite "function_type"(%arg_types, %empty_range : !pdl.range<type>, !pdl.range<type>) : !pdl.type
      %laundered = pdl.operation "builtin.unrealized_conversion_cast"(%fptr : !pdl.value) -> (%ftype : !pdl.type)
      %laundered_result = pdl.result 0 of %laundered
      %call_indirect = pdl.operation "func.call_indirect"(%laundered_result, %args : !pdl.value, !pdl.range<value>)
      pdl.replace %root with %call_indirect
    }
  }
  pdl.pattern @LowerCallWithResult : benefit(2) {
    %arg_types = pdl.types
    %args = pdl.operands : %arg_types
    %return_type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %func_name = pdl.attribute
    %root = pdl.operation "mid.call"(%args : !pdl.range<value>) {"ret_type" = %return_type_attr, "func_name" = %func_name} -> (%ptr_type : !pdl.type)
    pdl.rewrite %root {
      %callee = pdl.apply_native_rewrite "string_to_symbol"(%func_name : !pdl.attribute) : !pdl.attribute
      %fptr = pdl.operation "mid.addr_of" {"global_name" = %callee} -> (%ptr_type : !pdl.type)
      %fptr_result = pdl.result 0 of %fptr
      %return_type = pdl.apply_native_rewrite "type_attr_to_type"(%return_type_attr : !pdl.attribute) : !pdl.type
      %output_types = pdl.range %return_type : !pdl.type
      %ftype = pdl.apply_native_rewrite "function_type"(%arg_types, %output_types : !pdl.range<type>, !pdl.range<type>) : !pdl.type
      %laundered = pdl.operation "builtin.unrealized_conversion_cast"(%fptr_result : !pdl.value) -> (%ftype : !pdl.type)
      %laundered_result = pdl.result 0 of %laundered
      %call_indirect = pdl.operation "func.call_indirect"(%laundered_result, %args : !pdl.value, !pdl.range<value>) -> (%return_type : !pdl.type)
      %call_result = pdl.result 0 of %call_indirect
      %wrap = pdl.operation "mid.wrap"(%call_result : !pdl.value) -> (%ptr_type : !pdl.type)
      %wrap_result = pdl.result 0 of %wrap
      pdl.replace %root with (%wrap_result : !pdl.value)
    }
  }
  pdl.pattern @LowerCall : benefit(1) {
    %arg_types = pdl.types
    %args = pdl.operands : %arg_types
    %return_type_attr = pdl.attribute
    %ptr_type = pdl.type : !llvm.ptr
    %func_name = pdl.attribute
    %root = pdl.operation "mid.call"(%args : !pdl.range<value>) {"ret_type" = %return_type_attr, "func_name" = %func_name}
    pdl.rewrite %root {
      %callee = pdl.apply_native_rewrite "string_to_symbol"(%func_name : !pdl.attribute) : !pdl.attribute
      %fptr = pdl.operation "mid.addr_of" {"global_name" = %callee} -> (%ptr_type : !pdl.type)
      %fptr_result = pdl.result 0 of %fptr
      %return_type = pdl.apply_native_rewrite "type_attr_to_type"(%return_type_attr : !pdl.attribute) : !pdl.type
      %empty_range = pdl.range : !pdl.range<type>
      %ftype = pdl.apply_native_rewrite "function_type"(%arg_types, %empty_range : !pdl.range<type>, !pdl.range<type>) : !pdl.type
      %laundered = pdl.operation "builtin.unrealized_conversion_cast"(%fptr_result : !pdl.value) -> (%ftype : !pdl.type)
      %laundered_result = pdl.result 0 of %laundered
      %call_indirect = pdl.operation "func.call_indirect"(%laundered_result, %args : !pdl.value, !pdl.range<value>)
      pdl.replace %root with %call_indirect
    }
  }
  pdl.pattern @LowerFromBuffer : benefit(1) {
    // Match the operands and types
    %bool = pdl.type : i1
    %ptr_type = pdl.type : !llvm.ptr
    %ptr_type_attr = pdl.attribute = !llvm.ptr
    %vptr = pdl.operand : %ptr_type
    %buf = pdl.operand : %ptr_type
    %fat_base_type = pdl.type : !llvm.struct<(ptr, ptr, i64, i32, i32)>
    %fat_base_attr = pdl.attribute = !llvm.struct<(ptr, ptr, i64, i32, i32)>
    %i64_type = pdl.type : i64
    
    // Match the original operation
    %root = pdl.operation "mid.from_buffer"(%vptr, %buf : !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
    
    pdl.rewrite %root {
        // Allocate space for the fat pointer structure
        %alloca = pdl.operation "mid.alloc" {"typ" = %fat_base_attr} -> (%ptr_type : !pdl.type)
        %alloca_result = pdl.result 0 of %alloca
        
        // Get the data size from the vtable
        %indices_data_size = pdl.attribute = array<i32: 6>
        %data_size_ptr = pdl.operation "llvm.getelementptr"(%vptr : !pdl.value) {"elem_type" = %ptr_type_attr, "rawConstantIndices" = %indices_data_size} -> (%ptr_type : !pdl.type)
        %data_size_ptr_result = pdl.result 0 of %data_size_ptr
        %data_size = pdl.operation "llvm.load"(%data_size_ptr_result : !pdl.value) -> (%i64_type : !pdl.type)
        %data_size_result = pdl.result 0 of %data_size
        
        // Create threshold for small struct optimization
        %threshold_val = pdl.attribute = 128
        %threshold = pdl.operation "llvm.mlir.constant" {"value" = %threshold_val} -> (%i64_type : !pdl.type)
        %threshold_result = pdl.result 0 of %threshold
        
        // Compare size with threshold
        %le_pred = pdl.attribute = "LE"
        %predicate = pdl.apply_native_rewrite "map_cmpi"(%le_pred : !pdl.attribute) : !pdl.attribute
        %small_struct = pdl.operation "arith.cmpi"(%data_size_result, %threshold_result : !pdl.value, !pdl.value) {"predicate" = %predicate} -> (%bool : !pdl.type)
        %small_struct_result = pdl.result 0 of %small_struct
        
        // Malloc for large structures
        %callee = pdl.attribute = @bump_malloc
        %opsegsize_malloc = pdl.attribute = array<i32: 1, 0>
        %opbundlesize_malloc = pdl.attribute = array<i32>
        %malloc = pdl.operation "placeholder.call"(%data_size_result : !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %opsegsize_malloc, "op_bundle_sizes" = %opbundlesize_malloc} -> (%ptr_type : !pdl.type)
        %malloc_result = pdl.result 0 of %malloc
        
        // First memcpy to copy data to malloc result
        %false = pdl.attribute = 0
        %false_const = pdl.operation "llvm.mlir.constant" {"value" = %false} -> (%i64_type : !pdl.type)
        %false_const_result = pdl.result 0 of %false_const
        
        %intrin = pdl.attribute = "llvm.memcpy.inline.p0.p0.i64"
        %opsegsize = pdl.attribute = array<i32: 4, 0>
        %opbundlesize = pdl.attribute = array<i32>
        %memcpy0 = pdl.operation "llvm.call_intrinsic"(%buf, %malloc_result, %data_size_result, %false_const_result : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"intrin" = %intrin, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize}
        
        // Select between malloc result and direct buffer based on size
        %content_ptr = pdl.operation "arith.select"(%small_struct_result, %buf, %malloc_result : !pdl.value, !pdl.value, !pdl.value) -> (%ptr_type : !pdl.type)
        %content_ptr_result = pdl.result 0 of %content_ptr
        
        // Final memcpy to fat pointer structure
        %memcpy1 = pdl.operation "llvm.call_intrinsic"(%content_ptr_result, %alloca_result, %data_size_result, %false_const_result : !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"intrin" = %intrin, "operandSegmentSizes" = %opsegsize, "op_bundle_sizes" = %opbundlesize}
        
        pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @TupleBoxWithoutRegion : benefit(4) {
    %ptr = pdl.type : !llvm.ptr
    %source = pdl.operand
    %tuple = pdl.attribute = "tuple_typ"
    %typ = pdl.attribute
    %to = pdl.attribute
    %view = pdl.attribute
    %root = pdl.operation "mid.box"(%source : !pdl.value) {"from_typ_name" = %tuple, "from_typ" = %typ, "to_typ" = %to, "to_typ_name" = %view} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %null = pdl.operation "llvm.mlir.zero" -> (%ptr : !pdl.type)
      %region = pdl.result 0 of %null
      %box = pdl.operation "mid.box"(%source, %region : !pdl.value, !pdl.value) {"from_typ_name" = %tuple, "from_typ" = %typ, "to_typ" = %to, "to_typ_name" = %view} -> (%ptr : !pdl.type)
      pdl.replace %root with %box
    }
  }
  pdl.pattern @BoxTuple : benefit(4) {
    %ptr = pdl.type : !llvm.ptr
    %i64 = pdl.type : i64
    %source = pdl.operand
    %region = pdl.operand
    %tuple = pdl.attribute = "tuple_typ"
    %typ = pdl.attribute
    %to = pdl.attribute
    %view = pdl.attribute
    %root = pdl.operation "mid.box"(%source, %region : !pdl.value, !pdl.value) {"from_typ_name" = %tuple, "from_typ" = %typ, "to_typ" = %to, "to_typ_name" = %view} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %alloc = pdl.operation "mid.alloc" {"typ" = %to} -> (%ptr : !pdl.type)
      %box = pdl.result 0 of %alloc
      %symbol = pdl.attribute = @tuple_typ
      %address = pdl.operation "mid.addr_of" {"global_name" = %symbol} -> (%ptr : !pdl.type)
      %tag = pdl.result 0 of %address
      %store = pdl.operation "llvm.store"(%tag, %box : !pdl.value, !pdl.value)
      %measure = pdl.operation "mid.type_size" {"typ" = %typ} -> (%i64 : !pdl.type)
      %bytes = pdl.result 0 of %measure
      %fn = pdl.attribute = @TupleBoxStorage
      %args = pdl.attribute = array<i32: 3, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "placeholder.call"(%box, %bytes, %region : !pdl.value, !pdl.value, !pdl.value) {"callee" = %fn, "operandSegmentSizes" = %args, "op_bundle_sizes" = %bundles} -> (%ptr : !pdl.type)
      %data = pdl.result 0 of %call
      %volatile = pdl.attribute = false
      %copy = pdl.operation "llvm.intr.memcpy"(%data, %source, %bytes : !pdl.value, !pdl.value, !pdl.value) {"isVolatile" = %volatile}
      %offset = pdl.operation "mid.set_offset"(%box : !pdl.value) {"to_typ" = %view}
      pdl.replace %root with (%box : !pdl.value)
    }
  }
  pdl.pattern @LowerBox : benefit(2) {
    // Match the operands and types
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand : %ptr_type
    %region = pdl.operands
    %from_typ_attr = pdl.attribute
    %from_typ_size = pdl.attribute
    %onetwentyeight = pdl.attribute = 128
    pdl.apply_native_constraint "greater_than"(%from_typ_size, %onetwentyeight : !pdl.attribute, !pdl.attribute)
    %to_typ_attr = pdl.attribute
    %from_typ_name = pdl.attribute
    %to_typ_name = pdl.attribute
    
    // Match the original operation
    %root = pdl.operation "mid.box"(%operand, %region : !pdl.value, !pdl.range<value>) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name, "from_typ_size" = %from_typ_size} -> (%ptr_type : !pdl.type)
    
    pdl.rewrite %root {
        // Malloc for the data content
        %malloc = pdl.operation "mid.malloc"(%region : !pdl.range<value>) {"typ" = %from_typ_attr} -> (%ptr_type : !pdl.type)
        %malloc_result = pdl.result 0 of %malloc
        
        // Allocate space for the boxed structure
        %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
        %alloca_result = pdl.result 0 of %alloca
        
        // Get pointer to the data section
        %indices = pdl.attribute = array<i32: 0, 1>
        %gep0 = pdl.operation "llvm.getelementptr"(%alloca_result : !pdl.value) {"elem_type" = %to_typ_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
        %gep0_result = pdl.result 0 of %gep0
        
        // Copy the data to malloc'd space
        %memcpy = pdl.operation "mid.memcpy"(%operand, %malloc_result : !pdl.value, !pdl.value) {"type" = %from_typ_attr}
        
        // Get and store the vtable pointer
        %symbol = pdl.apply_native_rewrite "string_to_symbol"(%from_typ_name : !pdl.attribute) : !pdl.attribute
        %vptr = pdl.operation "mid.addr_of" {"global_name" = %symbol} -> (%ptr_type : !pdl.type)
        %vptr_result = pdl.result 0 of %vptr
        %store0 = pdl.operation "llvm.store"(%vptr_result, %alloca_result : !pdl.value, !pdl.value)
        
        // Calculate number of bytes for invariant
        %eight = pdl.attribute = 8
        %type_size_div = pdl.apply_native_rewrite "divide"(%from_typ_size, %eight : !pdl.attribute, !pdl.attribute) : !pdl.attribute
        %invariant0 = pdl.operation "mid.invariant"(%malloc_result : !pdl.value) {"num_bytes" = %type_size_div} -> (%ptr_type : !pdl.type)
        
        // Store the malloc'd pointer
        %store1 = pdl.operation "llvm.store"(%malloc_result, %gep0_result : !pdl.value, !pdl.value)
        
        // Set the offset for the boxed type
        %set_offset = pdl.operation "mid.set_offset"(%alloca_result : !pdl.value) {"to_typ" = %to_typ_name}
        pdl.replace %root with (%alloca_result : !pdl.value)
    }
}
pdl.pattern @LowerBoxSmall : benefit(1) {
    // Match the operands and types
    %ptr_type = pdl.type : !llvm.ptr
    %operand = pdl.operand : %ptr_type
    %region = pdl.operands
    %from_typ_attr = pdl.attribute
    %to_typ_attr = pdl.attribute
    %from_typ_name = pdl.attribute
    %to_typ_name = pdl.attribute
    
    // Match the original operation
    %root = pdl.operation "mid.box"(%operand, %region : !pdl.value, !pdl.range<value>) {"from_typ" = %from_typ_attr, "to_typ" = %to_typ_attr, "from_typ_name" = %from_typ_name, "to_typ_name" = %to_typ_name} -> (%ptr_type : !pdl.type)
    
    pdl.rewrite %root {
        // Allocate space for the boxed structure
        %alloca = pdl.operation "mid.alloc" {"typ" = %to_typ_attr} -> (%ptr_type : !pdl.type)
        %alloca_result = pdl.result 0 of %alloca
        
        // Get pointer to the data section
        %indices = pdl.attribute = array<i32: 0, 1>
        %gep0 = pdl.operation "llvm.getelementptr"(%alloca_result : !pdl.value) {"elem_type" = %to_typ_attr, "rawConstantIndices" = %indices} -> (%ptr_type : !pdl.type)
        %gep0_result = pdl.result 0 of %gep0
        
        // Get and store the vtable pointer
        %symbol = pdl.apply_native_rewrite "string_to_symbol"(%from_typ_name : !pdl.attribute) : !pdl.attribute
        %vptr = pdl.operation "mid.addr_of" {"global_name" = %symbol} -> (%ptr_type : !pdl.type)
        %vptr_result = pdl.result 0 of %vptr
        %store0 = pdl.operation "llvm.store"(%vptr_result, %alloca_result : !pdl.value, !pdl.value)
        
        // Copy the data directly into the boxed structure
        %memcpy = pdl.operation "mid.memcpy"(%operand, %gep0_result : !pdl.value, !pdl.value) {"type" = %from_typ_attr}

        // Inline payloads have no allocation region. Its ID is outside the 16-byte payload.
        %i32 = pdl.type : i32
        %i32_attr = pdl.attribute = i32
        %zero_attr = pdl.attribute = 0 : i32
        %zero = pdl.operation "llvm.mlir.constant" {"value" = %zero_attr} -> (%i32 : !pdl.type)
        %zero_value = pdl.result 0 of %zero
        %region_index = pdl.attribute = array<i32: 7>
        %region_slot = pdl.operation "llvm.getelementptr"(%alloca_result : !pdl.value) {"elem_type" = %i32_attr, "rawConstantIndices" = %region_index} -> (%ptr_type : !pdl.type)
        %region_ptr = pdl.result 0 of %region_slot
        %region_store = pdl.operation "llvm.store"(%zero_value, %region_ptr : !pdl.value, !pdl.value)
        
        // Set the offset for the boxed type
        %set_offset = pdl.operation "mid.set_offset"(%alloca_result : !pdl.value) {"to_typ" = %to_typ_name}
        pdl.replace %root with (%alloca_result : !pdl.value)
    }
  }
  pdl.pattern @LowerSetFlagWithOperand : benefit(2) {
    %ptr_type = pdl.type : !llvm.ptr
    %struct_typ_attr = pdl.attribute
    %ptr = pdl.operand
    %new_flag = pdl.operand
    %i64_attr = pdl.attribute = i64
    %root = pdl.operation "mid.setflag"(%ptr, %new_flag : !pdl.value, !pdl.value) {"struct_typ" = %struct_typ_attr}
    pdl.rewrite %root {
      %assign = pdl.operation "mid.assign"(%ptr, %new_flag : !pdl.value, !pdl.value) {"typ" = %i64_attr}
      pdl.replace %root with %assign
    }
  }
  pdl.pattern @LowerSetFlag : benefit(1) {
    %ptr_type = pdl.type : !llvm.ptr
    %struct_typ_attr = pdl.attribute
    %ptr = pdl.operand
    %typ_name = pdl.attribute
    %i64_attr = pdl.attribute = i64
    %root = pdl.operation "mid.setflag"(%ptr : !pdl.value) {"struct_typ" = %struct_typ_attr, "typ_name" = %typ_name}
    pdl.rewrite %root {
      %typ_symbol = pdl.apply_native_rewrite "string_to_symbol"(%typ_name : !pdl.attribute) : !pdl.attribute
      %typ_id = pdl.operation "mid.addr_of" {"global_name" = %typ_symbol} -> (%ptr_type : !pdl.type)
      %typ_id_result = pdl.result 0 of %typ_id
      %store = pdl.operation "llvm.store"(%typ_id_result, %ptr : !pdl.value, !pdl.value)
      pdl.replace %root with %store
    }
  }
}
