!fat = !llvm.struct<(ptr, ptr, i64, i32, i32)>
!erased = !llvm.struct<(ptr, i192)>
#root = #llvm.tbaa_root<id = "coroutine memory">
#data = #llvm.tbaa_type_desc<id = "data memory", members = {<#root, 0>}>
#published = #llvm.tbaa_type_desc<id = "published memory", members = {<#data, 0>}>
#program = #llvm.tbaa_type_desc<id = "program", members = {<#published, 0>}>
#field = #llvm.tbaa_type_desc<id = "object fields", members = {<#program, 0>}>
#field_tbaa = [#llvm.tbaa_tag<base_type = #field, access_type = #field, offset = 0>]
#program_tbaa = [#llvm.tbaa_tag<base_type = #program, access_type = #program, offset = 0>]
module attributes {ptalk.metadata = {field_tbaa = #field_tbaa}} {
  pdl.pattern @RequiredFunction : benefit(1) {
    %root = pdl.operand
    %attrs = pdl.attribute
    %fact = pdl.operation "interface.function"(%root : !pdl.value) {"declaration" = %attrs}
    pdl.rewrite %fact {
      %handle = pdl.type : !transform.any_op
      %functions = pdl.attribute = ["func.func"]
      %match = pdl.operation "transform.structured.match"(%root : !pdl.value) {"ops" = %functions, "op_attrs" = %attrs} -> (%handle : !pdl.type)
      %items = pdl.result 0 of %match
      %check = pdl.attribute = @require_definition
      %propagate = pdl.attribute = 1 : i32
      %require = pdl.operation "transform.include"(%items : !pdl.value) {"target" = %check, "failure_propagation_mode" = %propagate}
      pdl.erase %fact
    }
  }
  pdl.pattern @RequiredVtable : benefit(1) {
    %root = pdl.operand
    %attrs = pdl.attribute
    %fact = pdl.operation "interface.vtable"(%root : !pdl.value) {"declaration" = %attrs}
    pdl.rewrite %fact {
      %handle = pdl.type : !transform.any_op
      %tables = pdl.attribute = ["placeholder.global"]
      %match = pdl.operation "transform.structured.match"(%root : !pdl.value) {"ops" = %tables, "op_attrs" = %attrs} -> (%handle : !pdl.type)
      %items = pdl.result 0 of %match
      %check = pdl.attribute = @require_public
      %propagate = pdl.attribute = 1 : i32
      %require = pdl.operation "transform.include"(%items : !pdl.value) {"target" = %check, "failure_propagation_mode" = %propagate}
      pdl.erase %fact
    }
  }
  pdl.pattern @ObjectView : benefit(1) {
    %result = pdl.type : !fat
    %value = pdl.operand : %result
    %owner = pdl.attribute
    %op = pdl.operation "layout.view"(%value : !pdl.value) {"to_typ" = %owner} -> (%result : !pdl.type)
    pdl.rewrite %op {
      %ptr = pdl.type : !llvm.ptr
      %i32 = pdl.type : i32
      %zero = pdl.attribute = array<i64: 0>
      %three = pdl.attribute = array<i64: 3>
      %table = pdl.operation "llvm.extractvalue"(%value : !pdl.value) {"position" = %zero} -> (%ptr : !pdl.type)
      %vt = pdl.result 0 of %table
      %adjust = pdl.operation "layout.offset"(%vt : !pdl.value) {"owner" = %owner} -> (%i32 : !pdl.type)
      %offset = pdl.result 0 of %adjust
      %view = pdl.operation "llvm.insertvalue"(%value, %offset : !pdl.value, !pdl.value) {"position" = %three} -> (%result : !pdl.type)
      pdl.replace %op with %view
    }
  }
  pdl.pattern @AnyView : benefit(2) {
    %any = pdl.attribute = "any_typ"
    %fat = pdl.type : !fat
    %value = pdl.operand : %fat
    %op = pdl.operation "layout.view"(%value : !pdl.value) {"to_typ" = %any} -> (%fat : !pdl.type)
    pdl.rewrite %op { pdl.replace %op with (%value : !pdl.value) }
  }
  pdl.pattern @ErasedView : benefit(1) {
    %erased = pdl.type : !erased
    %value = pdl.operand : %erased
    %owner = pdl.attribute
    %fat = pdl.type : !fat
    %op = pdl.operation "layout.view"(%value : !pdl.value) {"to_typ" = %owner} -> (%fat : !pdl.type)
    pdl.rewrite %op {
      %ptr = pdl.type : !llvm.ptr
      %storage = pdl.operation "mid.wrap"(%value : !pdl.value) -> (%ptr : !pdl.type)
      %address = pdl.result 0 of %storage
      %read = pdl.operation "mid.unwrap"(%address : !pdl.value) -> (%fat : !pdl.type)
      %object = pdl.result 0 of %read
      %view = pdl.operation "layout.view"(%object : !pdl.value) {"to_typ" = %owner} -> (%fat : !pdl.type)
      pdl.replace %op with %view
    }
  }
  pdl.pattern @RepeatedView : benefit(2) {
    %value = pdl.operand
    %owner = pdl.attribute
    %fat = pdl.type : !fat
    %inner = pdl.operation "layout.view"(%value : !pdl.value) {"to_typ" = %owner} -> (%fat : !pdl.type)
    %view = pdl.result 0 of %inner
    %op = pdl.operation "layout.view"(%view : !pdl.value) {"to_typ" = %owner} -> (%fat : !pdl.type)
    pdl.rewrite %op {
      pdl.replace %op with (%view : !pdl.value)
    }
  }
  pdl.pattern @StoredField : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %source = pdl.operand : %ptr
    %owner = pdl.attribute
    %slot = pdl.attribute
    %bytes = pdl.attribute
    %type = pdl.attribute
    %op = pdl.operation "layout.field"(%source : !pdl.value) {"owner" = %owner, "offset" = %slot, "vtable_bytes" = %bytes, "original_type" = %type} -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %fat_attr = pdl.attribute = !fat
      %one = pdl.attribute = array<i32: 0, 1>
      %vt = pdl.operation "llvm.load"(%source : !pdl.value) -> (%ptr : !pdl.type)
      %address = pdl.operation "llvm.getelementptr"(%source : !pdl.value) {"elem_type" = %fat_attr, "rawConstantIndices" = %one} -> (%ptr : !pdl.type)
      %addr = pdl.result 0 of %address
      %data = pdl.operation "llvm.load"(%addr : !pdl.value) -> (%ptr : !pdl.type)
      %v = pdl.result 0 of %vt
      %d = pdl.result 0 of %data
      %pair = pdl.operation "layout.field_entry"(%v : !pdl.value) {"owner" = %owner, "offset" = %slot} -> (%ptr : !pdl.type)
      %entry = pdl.result 0 of %pair
      %result = pdl.apply_native_rewrite "type"(%type : !pdl.attribute) : !pdl.type
      %field = pdl.operation "layout.read_field"(%d, %entry : !pdl.value, !pdl.value) -> (%result : !pdl.type)
      %value = pdl.result 0 of %field
      %box = pdl.operation "mid.wrap"(%value : !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %op with %box
    }
  }
  pdl.pattern @StoredAnyField : benefit(2) {
    %ptr = pdl.type : !llvm.ptr
    %source = pdl.operand : %ptr
    %any = pdl.attribute = "any_typ"
    %slot = pdl.attribute
    %bytes = pdl.attribute
    %type = pdl.attribute
    %op = pdl.operation "layout.field"(%source : !pdl.value) {"owner" = %any, "offset" = %slot, "vtable_bytes" = %bytes, "original_type" = %type} -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %field = pdl.operation "mid.get_field"(%source : !pdl.value) {"offset" = %slot, "vtable_bytes" = %bytes, "original_type" = %type} -> (%ptr : !pdl.type)
      pdl.replace %op with %field
    }
  }
  pdl.pattern @OutputCell : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %group = pdl.operand : %ptr
    %index = pdl.attribute
    %op = pdl.operation "layout.output_cell"(%group : !pdl.value) {"index" = %index} -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %i64 = pdl.type : i64
      %constant = pdl.operation "arith.constant" {"value" = %index} -> (%i64 : !pdl.type)
      %position = pdl.result 0 of %constant
      %slice = pdl.operation "mid.region_slice"(%group, %position : !pdl.value, !pdl.value) -> (%ptr : !pdl.type)
      %slot = pdl.result 0 of %slice
      %cell = pdl.operation "mid.region_load"(%slot : !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %op with %cell
    }
  }
  pdl.pattern @InstanceSlot : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %receiver = pdl.operand
    %slot = pdl.attribute
    %bytes = pdl.attribute
    %op = pdl.operation "layout.method"(%receiver : !pdl.value) {"slot" = %slot, "vtable_bytes" = %bytes} -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %i32 = pdl.type : i32
      %zero = pdl.attribute = array<i64: 0>
      %three = pdl.attribute = array<i64: 3>
      %table = pdl.operation "llvm.extractvalue"(%receiver : !pdl.value) {"position" = %zero} -> (%ptr : !pdl.type)
      %vt = pdl.result 0 of %table
      %offset = pdl.operation "llvm.extractvalue"(%receiver : !pdl.value) {"position" = %three} -> (%i32 : !pdl.type)
      %adjustment = pdl.result 0 of %offset
      %method = pdl.operation "layout.selector"(%vt, %adjustment : !pdl.value, !pdl.value) {"slot" = %slot, "vtable_bytes" = %bytes} -> (%ptr : !pdl.type)
      pdl.replace %op with %method
    }
  }
  pdl.pattern @SelectorSlot : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %vt = pdl.operand : %ptr
    %adjustment = pdl.operand
    %slot = pdl.attribute
    %bytes = pdl.attribute
    %op = pdl.operation "layout.selector"(%vt, %adjustment : !pdl.value, !pdl.value) {"slot" = %slot, "vtable_bytes" = %bytes} -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      %element = pdl.attribute = !llvm.ptr
      %variable = pdl.attribute = array<i32: -2147483648>
      %invariant = pdl.operation "mid.invariant"(%vt : !pdl.value) {"num_bytes" = %bytes} -> (%ptr : !pdl.type)
      %base = pdl.operation "llvm.getelementptr"(%vt, %adjustment : !pdl.value, !pdl.value) {"elem_type" = %element, "rawConstantIndices" = %variable} -> (%ptr : !pdl.type)
      %view = pdl.result 0 of %base
      %field = pdl.operation "llvm.getelementptr"(%view : !pdl.value) {"elem_type" = %element, "rawConstantIndices" = %slot} -> (%ptr : !pdl.type)
      %address = pdl.result 0 of %field
      %selector = pdl.operation "llvm.load"(%address : !pdl.value) -> (%ptr : !pdl.type)
      pdl.replace %op with %selector
    }
  }
  pdl.pattern @IsSubtype : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %bool = pdl.type : i1
    %source = pdl.operand : %ptr
    %target = pdl.operand : %ptr
    %op = pdl.operation "layout.is_subtype"(%source, %target : !pdl.value, !pdl.value) -> (%bool : !pdl.type)
    pdl.rewrite %op {
      %i64 = pdl.type : i64
      %header = pdl.attribute = !llvm.struct<(array<3 x i64>, array<3 x ptr>)>
      %one = pdl.attribute = array<i32: 0, 0, 1>
      %two = pdl.attribute = array<i32: 0, 0, 2>
      %three = pdl.attribute = array<i32: 0, 1, 0>
      %four = pdl.attribute = array<i32: 0, 1, 1>
      %prime_slot = pdl.operation "llvm.getelementptr"(%source : !pdl.value) {"elem_type" = %header, "rawConstantIndices" = %one} -> (%ptr : !pdl.type)
      %size_slot = pdl.operation "llvm.getelementptr"(%source : !pdl.value) {"elem_type" = %header, "rawConstantIndices" = %two} -> (%ptr : !pdl.type)
      %test_slot = pdl.operation "llvm.getelementptr"(%source : !pdl.value) {"elem_type" = %header, "rawConstantIndices" = %three} -> (%ptr : !pdl.type)
      %table_slot = pdl.operation "llvm.getelementptr"(%source : !pdl.value) {"elem_type" = %header, "rawConstantIndices" = %four} -> (%ptr : !pdl.type)
      %a = pdl.result 0 of %prime_slot
      %b = pdl.result 0 of %size_slot
      %c = pdl.result 0 of %test_slot
      %d = pdl.result 0 of %table_slot
      %prime = pdl.operation "llvm.load"(%a : !pdl.value) -> (%i64 : !pdl.type)
      %size = pdl.operation "llvm.load"(%b : !pdl.value) -> (%i64 : !pdl.type)
      %test = pdl.operation "llvm.load"(%c : !pdl.value) -> (%ptr : !pdl.type)
      %table = pdl.operation "llvm.load"(%d : !pdl.value) -> (%ptr : !pdl.type)
      %id = pdl.operation "llvm.load"(%target : !pdl.value) -> (%i64 : !pdl.type)
      %address = pdl.operation "llvm.ptrtoint"(%target : !pdl.value) -> (%i64 : !pdl.type)
      %f = pdl.result 0 of %test
      %mask = pdl.result 0 of %size
      %coef = pdl.result 0 of %prime
      %key = pdl.result 0 of %id
      %candidate = pdl.result 0 of %address
      %entries = pdl.result 0 of %table
      %wrapper = pdl.attribute = @subtype_test_wrapper
      %segments = pdl.attribute = array<i32: 6, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "llvm.call"(%f, %mask, %coef, %key, %candidate, %entries : !pdl.value, !pdl.value, !pdl.value, !pdl.value, !pdl.value, !pdl.value) {"callee" = %wrapper, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%bool : !pdl.type)
      pdl.replace %op with %call
    }
  }
  pdl.pattern @TypeCache : benefit(1) {
    %values = pdl.operands
    %cache = pdl.attribute
    %ptr = pdl.type : !llvm.ptr
    %root = pdl.operation "mid.type_cache"(%values : !pdl.range<value>) {"cache" = %cache} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      pdl.apply_native_rewrite "type_cache"(%root : !pdl.operation)
    }
  }
  pdl.pattern @GetRegion : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %object = pdl.operand
    %offset = pdl.attribute
    %bytes = pdl.attribute
    %root = pdl.operation "mid.get_region"(%object : !pdl.value) {"offset" = %offset, "vtable_bytes" = %bytes} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %accessor = pdl.operation "mid.field_access"(%object : !pdl.value) {"offset" = %offset, "vtable_bytes" = %bytes} -> (%ptr : !pdl.type)
      %callee = pdl.result 0 of %accessor
      %fat = pdl.type : !fat
      %unwrap = pdl.operation "mid.unwrap"(%object : !pdl.value) -> (%fat : !pdl.type)
      %receiver = pdl.result 0 of %unwrap
      %segments = pdl.attribute = array<i32: 2, 0>
      %bundles = pdl.attribute = array<i32>
      %unit = pdl.attribute = unit
      %reads = pdl.attribute = #llvm.memory_effects<other = read, argMem = read, inaccessibleMem = none>
      %call = pdl.operation "llvm.call"(%callee, %receiver : !pdl.value, !pdl.value) {"operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles, "no_unwind" = %unit, "will_return" = %unit, "memory_effects" = %reads} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }
  pdl.pattern @GetTypeField : benefit(1) {
    %ptr = pdl.type : !llvm.ptr
    %input = pdl.operand
    %offset = pdl.attribute
    %vtable_bytes = pdl.attribute
    %root = pdl.operation "mid.get_type_field"(%input : !pdl.value) {"offset" = %offset, "vtable_bytes" = %vtable_bytes} -> (%ptr : !pdl.type)
    pdl.rewrite %root {
      %fat = pdl.attribute = !fat
      %indices = pdl.attribute = array<i32: 0, 1>
      %address = pdl.operation "llvm.getelementptr"(%input : !pdl.value) {"elem_type" = %fat, "rawConstantIndices" = %indices} -> (%ptr : !pdl.type)
      %address_value = pdl.result 0 of %address
      %data = pdl.operation "llvm.load"(%address_value : !pdl.value) -> (%ptr : !pdl.type)
      %data_value = pdl.result 0 of %data
      %accessor = pdl.operation "mid.field_access"(%input : !pdl.value) {"offset" = %offset, "vtable_bytes" = %vtable_bytes} -> (%ptr : !pdl.type)
      %accessor_value = pdl.result 0 of %accessor
      %callee = pdl.attribute = @typegetter_wrapper
      %segments = pdl.attribute = array<i32: 2, 0>
      %bundles = pdl.attribute = array<i32>
      %call = pdl.operation "llvm.call"(%accessor_value, %data_value : !pdl.value, !pdl.value) {"callee" = %callee, "operandSegmentSizes" = %segments, "op_bundle_sizes" = %bundles} -> (%ptr : !pdl.type)
      pdl.replace %root with %call
    }
  }
  pdl.pattern @Function : benefit(1) {
    %op = pdl.operation "mid.func"
    pdl.rewrite %op {
      pdl.apply_native_rewrite "function"(%op : !pdl.operation)
    }
  }
  pdl.pattern @CaptureTypes : benefit(1) {
    %values = pdl.operands
    %ptr = pdl.type : !llvm.ptr
    %op = pdl.operation "mid.capture_types"(%values : !pdl.range<value>) -> (%ptr : !pdl.type)
    pdl.rewrite %op {
      pdl.apply_native_rewrite "capture_types"(%op : !pdl.operation)
    }
  }
  pdl.pattern @GetField : benefit(1) {
    %input = pdl.operand
    %type = pdl.type
    %original = pdl.attribute
    %offset = pdl.attribute
    %vtable_bytes = pdl.attribute
    %op = pdl.operation "mid.get_field"(%input : !pdl.value) {"original_type" = %original, "offset" = %offset, "vtable_bytes" = %vtable_bytes} -> (%type : !pdl.type)
    pdl.rewrite %op {
      %result = pdl.apply_native_rewrite "type"(%original : !pdl.attribute) : !pdl.type
      %get = pdl.operation "layout.field_value"(%input : !pdl.value) {"offset" = %offset, "vtable_bytes" = %vtable_bytes} -> (%result : !pdl.type)
      %value = pdl.result 0 of %get
      %box = pdl.operation "mid.wrap"(%value : !pdl.value) -> (%type : !pdl.type)
      pdl.replace %op with %box
    }
  }
  pdl.pattern @FieldValue : benefit(1) {
    %input = pdl.operand
    %type = pdl.type
    %offset = pdl.attribute
    %vtable_bytes = pdl.attribute
    %op = pdl.operation "layout.field_value"(%input : !pdl.value) {"offset" = %offset, "vtable_bytes" = %vtable_bytes} -> (%type : !pdl.type)
    %elem_type_attr = pdl.attribute = !fat
    %raw_constant_indices_attr = pdl.attribute = array<i32: 0, 1>
    pdl.rewrite %op {
      %ptr = pdl.type : !llvm.ptr
      %data_address = pdl.operation "llvm.getelementptr"(%input : !pdl.value) {"elem_type" = %elem_type_attr, "rawConstantIndices" = %raw_constant_indices_attr} -> (%ptr : !pdl.type)
      %data_address_value = pdl.result 0 of %data_address
      %data = pdl.operation "llvm.load"(%data_address_value : !pdl.value) -> (%ptr : !pdl.type)
      %data_value = pdl.result 0 of %data
      %pair = pdl.operation "mid.field_access"(%input : !pdl.value) {"offset" = %offset, "vtable_bytes" = %vtable_bytes} -> (%ptr : !pdl.type)
      %pair_value = pdl.result 0 of %pair
      %field = pdl.operation "layout.read_field"(%data_value, %pair_value : !pdl.value, !pdl.value) -> (%type : !pdl.type)
      pdl.replace %op with %field
    }
  }
  pdl.pattern @ReadField : benefit(1) {
    %data_value = pdl.operand
    %pair_value = pdl.operand
    %type = pdl.type
    %op = pdl.operation "layout.read_field"(%data_value, %pair_value : !pdl.value, !pdl.value) -> (%type : !pdl.type)
    %elem_type_attr2 = pdl.attribute = !llvm.struct<(ptr, ptr)>
    %raw_constant_indices_attr2 = pdl.attribute = array<i32: 0, 0>
    %invariant_attr = pdl.attribute = unit
    pdl.rewrite %op {
      %ptr = pdl.type : !llvm.ptr
      %getter_address = pdl.operation "llvm.getelementptr"(%pair_value : !pdl.value) {"elem_type" = %elem_type_attr2, "rawConstantIndices" = %raw_constant_indices_attr2} -> (%ptr : !pdl.type)
      %getter_address_value = pdl.result 0 of %getter_address
      %getter = pdl.operation "llvm.load"(%getter_address_value : !pdl.value) {"invariant" = %invariant_attr} -> (%ptr : !pdl.type)
      %getter_value = pdl.result 0 of %getter
      %call = pdl.operation "layout.getter_call"(%getter_value, %data_value : !pdl.value, !pdl.value) -> (%type : !pdl.type)
      pdl.replace %op with %call
    }
  }
  // Keep the offset fact on the copied value, allowing an unused getter to disappear.
  pdl.pattern @CanonicalGetter : benefit(2) {
    %input = pdl.operand
    %type = pdl.type
    %original = pdl.attribute
    %offset = pdl.attribute
    %vtable_bytes = pdl.attribute
    %name = pdl.attribute
    %op = pdl.operation "mid.get_field"(%input : !pdl.value) {"original_type" = %original, "offset" = %offset, "vtable_bytes" = %vtable_bytes, "assumed_type" = %name} -> (%type : !pdl.type)
    pdl.rewrite %op {
      %get = pdl.operation "mid.get_field"(%input : !pdl.value) {"original_type" = %original, "offset" = %offset, "vtable_bytes" = %vtable_bytes} -> (%type : !pdl.type)
      %value = pdl.result 0 of %get
      %offset_op = pdl.operation "mid.set_offset"(%value : !pdl.value) {"to_typ" = %name}
      pdl.replace %op with (%value : !pdl.value)
    }
  }
  pdl.pattern @GetterCall : benefit(1) {
    %callee = pdl.operand
    %data = pdl.operand
    %type = pdl.type
    %op = pdl.operation "layout.getter_call"(%callee, %data : !pdl.value, !pdl.value) -> (%type : !pdl.type)
    %operand_segment_sizes_attr = pdl.attribute = array<i32: 2, 0>
    %op_bundle_sizes_attr = pdl.attribute = array<i32>
    %no_unwind_attr = pdl.attribute = unit
    %memory_effects_attr = pdl.attribute = #llvm.memory_effects<other = none, argMem = read, inaccessibleMem = none>
    %tbaa_attr = pdl.attribute = #field_tbaa
    pdl.rewrite %op {
      %call = pdl.operation "llvm.call"(%callee, %data : !pdl.value, !pdl.value) {"operandSegmentSizes" = %operand_segment_sizes_attr, "op_bundle_sizes" = %op_bundle_sizes_attr, "no_unwind" = %no_unwind_attr, "will_return" = %no_unwind_attr, "memory_effects" = %memory_effects_attr, "tbaa" = %tbaa_attr} -> (%type : !pdl.type)
      pdl.replace %op with %call
    }
  }
  pdl.pattern @ErasedGetterCall : benefit(2) {
    %callee = pdl.operand
    %data = pdl.operand
    %type = pdl.type : !erased
    %op = pdl.operation "layout.getter_call"(%callee, %data : !pdl.value, !pdl.value) -> (%type : !pdl.type)
    %operand_segment_sizes_attr = pdl.attribute = array<i32: 2, 0>
    %op_bundle_sizes_attr = pdl.attribute = array<i32>
    %no_unwind_attr = pdl.attribute = unit
    %memory_effects_attr = pdl.attribute = #llvm.memory_effects<other = none, argMem = read, inaccessibleMem = readwrite>
    %tbaa_attr = pdl.attribute = #program_tbaa
    pdl.rewrite %op {
      %call = pdl.operation "llvm.call"(%callee, %data : !pdl.value, !pdl.value) {"operandSegmentSizes" = %operand_segment_sizes_attr, "op_bundle_sizes" = %op_bundle_sizes_attr, "no_unwind" = %no_unwind_attr, "will_return" = %no_unwind_attr, "memory_effects" = %memory_effects_attr, "tbaa" = %tbaa_attr} -> (%type : !pdl.type)
      pdl.replace %op with %call
    }
  }
  pdl.pattern @FieldAccess : benefit(1) {
    %input = pdl.operand
    %ptr = pdl.type : !llvm.ptr
    %offset = pdl.attribute
    %op = pdl.operation "mid.field_access"(%input : !pdl.value) {"offset" = %offset} -> (%ptr : !pdl.type)
    %elem_type_attr = pdl.attribute = !fat
    %raw_constant_indices_attr = pdl.attribute = array<i32: 0, 3>
    %elem_type_attr2 = pdl.attribute = !llvm.ptr
    %raw_constant_indices_attr2 = pdl.attribute = array<i32: -2147483648>
    %invariant_attr = pdl.attribute = unit
    pdl.rewrite %op {
      %i32 = pdl.type : i32
      %vtable = pdl.operation "llvm.load"(%input : !pdl.value) -> (%ptr : !pdl.type)
      %vtable_value = pdl.result 0 of %vtable
      %adjustment_address = pdl.operation "llvm.getelementptr"(%input : !pdl.value) {"elem_type" = %elem_type_attr, "rawConstantIndices" = %raw_constant_indices_attr} -> (%ptr : !pdl.type)
      %adjustment_address_value = pdl.result 0 of %adjustment_address
      %adjustment = pdl.operation "llvm.load"(%adjustment_address_value : !pdl.value) -> (%i32 : !pdl.type)
      %adjustment_value = pdl.result 0 of %adjustment
      %adjusted = pdl.operation "llvm.getelementptr"(%vtable_value, %adjustment_value : !pdl.value, !pdl.value) {"elem_type" = %elem_type_attr2, "rawConstantIndices" = %raw_constant_indices_attr2} -> (%ptr : !pdl.type)
      %adjusted_value = pdl.result 0 of %adjusted
      %index = pdl.apply_native_rewrite "index"(%offset : !pdl.attribute) : !pdl.attribute
      %address = pdl.operation "llvm.getelementptr"(%adjusted_value : !pdl.value) {"elem_type" = %elem_type_attr2, "rawConstantIndices" = %index} -> (%ptr : !pdl.type)
      %address_value = pdl.result 0 of %address
      %load = pdl.operation "llvm.load"(%address_value : !pdl.value) {"invariant" = %invariant_attr} -> (%ptr : !pdl.type)
      pdl.replace %op with %load
    }
  }
  pdl.pattern @SetField : benefit(1) {
    %input = pdl.operand
    %value = pdl.operand
    %original = pdl.attribute
    %offset = pdl.attribute
    %vtable_bytes = pdl.attribute
    %op = pdl.operation "mid.set_field"(%input, %value : !pdl.value, !pdl.value) {"original_type" = %original, "offset" = %offset, "vtable_bytes" = %vtable_bytes}
    %elem_type_attr = pdl.attribute = !fat
    %raw_constant_indices_attr = pdl.attribute = array<i32: 0, 1>
    %elem_type_attr2 = pdl.attribute = !llvm.struct<(ptr, ptr)>
    %invariant_attr = pdl.attribute = unit
    %operand_segment_sizes_attr = pdl.attribute = array<i32: 3, 0>
    %op_bundle_sizes_attr = pdl.attribute = array<i32>
    %memory_effects_attr = pdl.attribute = #llvm.memory_effects<other = none, argMem = readwrite, inaccessibleMem = none>
    %tbaa_attr = pdl.attribute = #program_tbaa
    pdl.rewrite %op {
      %ptr = pdl.type : !llvm.ptr
      %value_type = pdl.apply_native_rewrite "type"(%original : !pdl.attribute) : !pdl.type
      %data_address = pdl.operation "llvm.getelementptr"(%input : !pdl.value) {"elem_type" = %elem_type_attr, "rawConstantIndices" = %raw_constant_indices_attr} -> (%ptr : !pdl.type)
      %data_address_value = pdl.result 0 of %data_address
      %data = pdl.operation "llvm.load"(%data_address_value : !pdl.value) -> (%ptr : !pdl.type)
      %data_value = pdl.result 0 of %data
      %pair = pdl.operation "mid.field_access"(%input : !pdl.value) {"offset" = %offset, "vtable_bytes" = %vtable_bytes} -> (%ptr : !pdl.type)
      %pair_value = pdl.result 0 of %pair
      %setter_address = pdl.operation "llvm.getelementptr"(%pair_value : !pdl.value) {"elem_type" = %elem_type_attr2, "rawConstantIndices" = %raw_constant_indices_attr} -> (%ptr : !pdl.type)
      %setter_address_value = pdl.result 0 of %setter_address
      %setter = pdl.operation "llvm.load"(%setter_address_value : !pdl.value) {"invariant" = %invariant_attr} -> (%ptr : !pdl.type)
      %setter_value = pdl.result 0 of %setter
      %unwrap = pdl.operation "mid.unwrap"(%value : !pdl.value) -> (%value_type : !pdl.type)
      %unwrapped = pdl.result 0 of %unwrap
      %call = pdl.operation "llvm.call"(%setter_value, %data_value, %unwrapped : !pdl.value, !pdl.value, !pdl.value) {"operandSegmentSizes" = %operand_segment_sizes_attr, "op_bundle_sizes" = %op_bundle_sizes_attr, "no_unwind" = %invariant_attr, "will_return" = %invariant_attr, "memory_effects" = %memory_effects_attr, "tbaa" = %tbaa_attr}
      pdl.erase %op
    }
  }
  pdl.pattern @TypeDef : benefit(1) {
    %class_name = pdl.attribute
    %methods = pdl.attribute
    %hash_tbl = pdl.attribute
    %offset_tbl = pdl.attribute
    %prime = pdl.attribute
    %hash_id = pdl.attribute
    %data_size_fn = pdl.attribute
    %box_fn = pdl.attribute
    %unbox_fn = pdl.attribute
    %size_fn = pdl.attribute
    %match_fn = pdl.attribute
    %project_fn = pdl.attribute
    %op = pdl.operation "mid.typedef" {"class_name" = %class_name, "methods" = %methods, "hash_tbl" = %hash_tbl, "offset_tbl" = %offset_tbl, "prime" = %prime, "hash_id" = %hash_id, "data_size_fn" = %data_size_fn, "box_fn" = %box_fn, "unbox_fn" = %unbox_fn, "size_fn" = %size_fn, "match_fn" = %match_fn, "project_fn" = %project_fn}
    %external = pdl.attribute = #llvm.linkage<external>
    %constant = pdl.attribute = unit
    %address_space = pdl.attribute = 0 : i32
    %is_hash = pdl.attribute = true
    %is_values = pdl.attribute = false
    %hash_suffix = pdl.attribute = "_hashtbl"
    %offset_suffix = pdl.attribute = "_offset_tbl"
    %subtype_name = pdl.attribute = "subtype_test"
    %i0 = pdl.attribute = array<i64: 0>
    %i1 = pdl.attribute = array<i64: 1>
    %i2 = pdl.attribute = array<i64: 2>
    %i3 = pdl.attribute = array<i64: 3>
    %i4 = pdl.attribute = array<i64: 4>
    %i5 = pdl.attribute = array<i64: 5>
    %i6 = pdl.attribute = array<i64: 6>
    pdl.rewrite %op {
      %ptr = pdl.type : !llvm.ptr
      %i32 = pdl.type : i32
      %i64 = pdl.type : i64
      %hash_name = pdl.apply_native_rewrite "suffix"(%class_name, %hash_suffix : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %hash_array = pdl.apply_native_rewrite "array_type"(%hash_tbl, %ptr : !pdl.attribute, !pdl.type) : !pdl.type
      // The ancestor table ends with a matcher, a region projection, a field
      // layout for compaction and the index and targets for frame-free calls.
      %hooks = pdl.apply_native_rewrite "array_type"(%project_fn, %ptr : !pdl.attribute, !pdl.type) : !pdl.type
      %hash_parts = pdl.range %hash_array, %ptr, %hooks : !pdl.type, !pdl.type, !pdl.type
      %hash_type = pdl.apply_native_rewrite "struct_type"(%hash_parts : !pdl.range<type>) : !pdl.type
      %hash_attr = pdl.apply_native_rewrite "attribute"(%hash_type : !pdl.type) : !pdl.attribute
      %hash_global = pdl.operation "mid.global" {"sym_name" = %hash_name, "global_type" = %hash_attr, "linkage" = %external, "constant" = %constant, "addr_space" = %address_space}
      %hash_body = pdl.apply_native_rewrite "body"(%hash_global : !pdl.operation) : !pdl.operation
      %hash_value = pdl.apply_native_rewrite "array"(%hash_tbl, %hash_array, %is_hash : !pdl.attribute, !pdl.type, !pdl.attribute) : !pdl.value
      %hash_undef = pdl.operation "llvm.mlir.undef" -> (%hash_type : !pdl.type)
      %hash_undef_value = pdl.result 0 of %hash_undef
      %hash_prefix = pdl.operation "llvm.insertvalue"(%hash_undef_value, %hash_value : !pdl.value, !pdl.value) {"position" = %i0} -> (%hash_type : !pdl.type)
      %hash_prefix_value = pdl.result 0 of %hash_prefix
      %match_symbol = pdl.apply_native_rewrite "symbol"(%match_fn : !pdl.attribute) : !pdl.attribute
      %match_addr = pdl.operation "mid.addr_of" {"global_name" = %match_symbol} -> (%ptr : !pdl.type)
      %match_value = pdl.result 0 of %match_addr
      %hash_complete = pdl.operation "llvm.insertvalue"(%hash_prefix_value, %match_value : !pdl.value, !pdl.value) {"position" = %i1} -> (%hash_type : !pdl.type)
      %hash_complete_value = pdl.result 0 of %hash_complete
      %hook_values = pdl.apply_native_rewrite "array"(%project_fn, %hooks, %is_values : !pdl.attribute, !pdl.type, !pdl.attribute) : !pdl.value
      %info = pdl.operation "llvm.insertvalue"(%hash_complete_value, %hook_values : !pdl.value, !pdl.value) {"position" = %i2} -> (%hash_type : !pdl.type)
      %info_value = pdl.result 0 of %info
      %hash_return = pdl.operation "llvm.return"(%info_value : !pdl.value)
      pdl.apply_native_rewrite "before"(%op : !pdl.operation)
      %offset_name = pdl.apply_native_rewrite "suffix"(%class_name, %offset_suffix : !pdl.attribute, !pdl.attribute) : !pdl.attribute
      %offset_type = pdl.apply_native_rewrite "array_type"(%offset_tbl, %i32 : !pdl.attribute, !pdl.type) : !pdl.type
      %offset_attr = pdl.apply_native_rewrite "attribute"(%offset_type : !pdl.type) : !pdl.attribute
      %offset_global = pdl.operation "mid.global" {"sym_name" = %offset_name, "global_type" = %offset_attr, "linkage" = %external, "constant" = %constant, "addr_space" = %address_space}
      %offset_body = pdl.apply_native_rewrite "body"(%offset_global : !pdl.operation) : !pdl.operation
      %offset_value = pdl.apply_native_rewrite "array"(%offset_tbl, %offset_type, %is_values : !pdl.attribute, !pdl.type, !pdl.attribute) : !pdl.value
      %offset_return = pdl.operation "llvm.return"(%offset_value : !pdl.value)
      pdl.apply_native_rewrite "before"(%op : !pdl.operation)
      %integers = pdl.type : !llvm.array<3 x i64>
      %pointers = pdl.type : !llvm.array<7 x ptr>
      %entries = pdl.apply_native_rewrite "array_type"(%methods, %ptr : !pdl.attribute, !pdl.type) : !pdl.type
      %parts = pdl.range %integers, %pointers, %entries : !pdl.type, !pdl.type, !pdl.type
      %vtable = pdl.apply_native_rewrite "struct_type"(%parts : !pdl.range<type>) : !pdl.type
      %vtable_attr = pdl.apply_native_rewrite "attribute"(%vtable : !pdl.type) : !pdl.attribute
      %global = pdl.operation "mid.global" {"sym_name" = %class_name, "global_type" = %vtable_attr, "linkage" = %external, "constant" = %constant, "addr_space" = %address_space, "ptalk.vtable" = %constant, "ptalk.slots" = %methods}
      %body = pdl.apply_native_rewrite "body"(%global : !pdl.operation) : !pdl.operation
      %undef = pdl.operation "llvm.mlir.undef" -> (%vtable : !pdl.type)
      %undef_value = pdl.result 0 of %undef
      %count = pdl.apply_native_rewrite "count"(%hash_tbl : !pdl.attribute) : !pdl.attribute
      %ints = pdl.operation "llvm.mlir.undef" -> (%integers : !pdl.type)
      %ints_value = pdl.result 0 of %ints
      %hash_id_op = pdl.operation "llvm.mlir.constant" {"value" = %hash_id} -> (%i64 : !pdl.type)
      %hash_id_value = pdl.result 0 of %hash_id_op
      %ints0 = pdl.operation "llvm.insertvalue"(%ints_value, %hash_id_value : !pdl.value, !pdl.value) {"position" = %i0} -> (%integers : !pdl.type)
      %ints0_value = pdl.result 0 of %ints0
      %prime_op = pdl.operation "llvm.mlir.constant" {"value" = %prime} -> (%i64 : !pdl.type)
      %prime_value = pdl.result 0 of %prime_op
      %ints1 = pdl.operation "llvm.insertvalue"(%ints0_value, %prime_value : !pdl.value, !pdl.value) {"position" = %i1} -> (%integers : !pdl.type)
      %ints1_value = pdl.result 0 of %ints1
      %count_op = pdl.operation "llvm.mlir.constant" {"value" = %count} -> (%i64 : !pdl.type)
      %count_value = pdl.result 0 of %count_op
      %ints2 = pdl.operation "llvm.insertvalue"(%ints1_value, %count_value : !pdl.value, !pdl.value) {"position" = %i2} -> (%integers : !pdl.type)
      %ints2_value = pdl.result 0 of %ints2
      %a = pdl.operation "llvm.insertvalue"(%undef_value, %ints2_value : !pdl.value, !pdl.value) {"position" = %i0} -> (%vtable : !pdl.type)
      %a_value = pdl.result 0 of %a
      %ptrs = pdl.operation "llvm.mlir.undef" -> (%pointers : !pdl.type)
      %ptrs_value = pdl.result 0 of %ptrs
      %p0_symbol = pdl.apply_native_rewrite "symbol"(%subtype_name : !pdl.attribute) : !pdl.attribute
      %p0_address = pdl.operation "mid.addr_of" {"global_name" = %p0_symbol} -> (%ptr : !pdl.type)
      %p0_value = pdl.result 0 of %p0_address
      %ptrs0 = pdl.operation "llvm.insertvalue"(%ptrs_value, %p0_value : !pdl.value, !pdl.value) {"position" = %i0} -> (%pointers : !pdl.type)
      %ptrs0_value = pdl.result 0 of %ptrs0
      %p1_symbol = pdl.apply_native_rewrite "symbol"(%hash_name : !pdl.attribute) : !pdl.attribute
      %p1_address = pdl.operation "mid.addr_of" {"global_name" = %p1_symbol} -> (%ptr : !pdl.type)
      %p1_value = pdl.result 0 of %p1_address
      %ptrs1 = pdl.operation "llvm.insertvalue"(%ptrs0_value, %p1_value : !pdl.value, !pdl.value) {"position" = %i1} -> (%pointers : !pdl.type)
      %ptrs1_value = pdl.result 0 of %ptrs1
      %p2_symbol = pdl.apply_native_rewrite "symbol"(%offset_name : !pdl.attribute) : !pdl.attribute
      %p2_address = pdl.operation "mid.addr_of" {"global_name" = %p2_symbol} -> (%ptr : !pdl.type)
      %p2_value = pdl.result 0 of %p2_address
      %ptrs2 = pdl.operation "llvm.insertvalue"(%ptrs1_value, %p2_value : !pdl.value, !pdl.value) {"position" = %i2} -> (%pointers : !pdl.type)
      %ptrs2_value = pdl.result 0 of %ptrs2
      %p3_symbol = pdl.apply_native_rewrite "symbol"(%data_size_fn : !pdl.attribute) : !pdl.attribute
      %p3_address = pdl.operation "mid.addr_of" {"global_name" = %p3_symbol} -> (%ptr : !pdl.type)
      %p3_value = pdl.result 0 of %p3_address
      %ptrs3 = pdl.operation "llvm.insertvalue"(%ptrs2_value, %p3_value : !pdl.value, !pdl.value) {"position" = %i3} -> (%pointers : !pdl.type)
      %ptrs3_value = pdl.result 0 of %ptrs3
      %p4_symbol = pdl.apply_native_rewrite "symbol"(%box_fn : !pdl.attribute) : !pdl.attribute
      %p4_address = pdl.operation "mid.addr_of" {"global_name" = %p4_symbol} -> (%ptr : !pdl.type)
      %p4_value = pdl.result 0 of %p4_address
      %ptrs4 = pdl.operation "llvm.insertvalue"(%ptrs3_value, %p4_value : !pdl.value, !pdl.value) {"position" = %i4} -> (%pointers : !pdl.type)
      %ptrs4_value = pdl.result 0 of %ptrs4
      %p5_symbol = pdl.apply_native_rewrite "symbol"(%unbox_fn : !pdl.attribute) : !pdl.attribute
      %p5_address = pdl.operation "mid.addr_of" {"global_name" = %p5_symbol} -> (%ptr : !pdl.type)
      %p5_value = pdl.result 0 of %p5_address
      %ptrs5 = pdl.operation "llvm.insertvalue"(%ptrs4_value, %p5_value : !pdl.value, !pdl.value) {"position" = %i5} -> (%pointers : !pdl.type)
      %ptrs5_value = pdl.result 0 of %ptrs5
      %p6_symbol = pdl.apply_native_rewrite "symbol"(%size_fn : !pdl.attribute) : !pdl.attribute
      %p6_address = pdl.operation "mid.addr_of" {"global_name" = %p6_symbol} -> (%ptr : !pdl.type)
      %p6_value = pdl.result 0 of %p6_address
      %ptrs6 = pdl.operation "llvm.insertvalue"(%ptrs5_value, %p6_value : !pdl.value, !pdl.value) {"position" = %i6} -> (%pointers : !pdl.type)
      %ptrs6_value = pdl.result 0 of %ptrs6
      %b = pdl.operation "llvm.insertvalue"(%a_value, %ptrs6_value : !pdl.value, !pdl.value) {"position" = %i1} -> (%vtable : !pdl.type)
      %b_value = pdl.result 0 of %b
      %entries_value = pdl.apply_native_rewrite "array"(%methods, %entries, %is_values : !pdl.attribute, !pdl.type, !pdl.attribute) : !pdl.value
      %c = pdl.operation "llvm.insertvalue"(%b_value, %entries_value : !pdl.value, !pdl.value) {"position" = %i2} -> (%vtable : !pdl.type)
      %c_value = pdl.result 0 of %c
      %ret = pdl.operation "llvm.return"(%c_value : !pdl.value)
      pdl.erase %op
    }
  }
  pdl.pattern @Accessor : benefit(1) {
    %name = pdl.attribute
    %getter = pdl.attribute
    %setter = pdl.attribute
    %op = pdl.operation "mid.accessor_def" {"meth_name" = %name, "getter_name" = %getter, "setter_name" = %setter}
    %type_attr = pdl.attribute = !llvm.struct<(ptr, ptr)>
    %linkage = pdl.attribute = #llvm.linkage<internal>
    %constant = pdl.attribute = unit
    %address_space = pdl.attribute = 0 : i32
    %first = pdl.attribute = array<i64: 0>
    %second = pdl.attribute = array<i64: 1>
    pdl.rewrite %op {
      %ptr = pdl.type : !llvm.ptr
      %pair = pdl.type : !llvm.struct<(ptr, ptr)>
      %global = pdl.operation "mid.global" {"sym_name" = %name, "global_type" = %type_attr, "linkage" = %linkage, "constant" = %constant, "addr_space" = %address_space}
      %body = pdl.apply_native_rewrite "body"(%global : !pdl.operation) : !pdl.operation
      %getter_symbol = pdl.apply_native_rewrite "symbol"(%getter : !pdl.attribute) : !pdl.attribute
      %setter_symbol = pdl.apply_native_rewrite "symbol"(%setter : !pdl.attribute) : !pdl.attribute
      %get = pdl.operation "mid.addr_of" {"global_name" = %getter_symbol} -> (%ptr : !pdl.type)
      %get_value = pdl.result 0 of %get
      %set = pdl.operation "mid.addr_of" {"global_name" = %setter_symbol} -> (%ptr : !pdl.type)
      %set_value = pdl.result 0 of %set
      %undef = pdl.operation "llvm.mlir.undef" -> (%pair : !pdl.type)
      %undef_value = pdl.result 0 of %undef
      %a = pdl.operation "llvm.insertvalue"(%undef_value, %get_value : !pdl.value, !pdl.value) {"position" = %first} -> (%pair : !pdl.type)
      %a_value = pdl.result 0 of %a
      %b = pdl.operation "llvm.insertvalue"(%a_value, %set_value : !pdl.value, !pdl.value) {"position" = %second} -> (%pair : !pdl.type)
      %b_value = pdl.result 0 of %b
      %ret = pdl.operation "llvm.return"(%b_value : !pdl.value)
      pdl.erase %op
    }
  }
  pdl.pattern @DataSize : benefit(1) {
    %op = pdl.operation "mid.data_size_def"
    pdl.rewrite %op {
      pdl.apply_native_rewrite "data_size"(%op : !pdl.operation)
    }
  }
  pdl.pattern @Getter : benefit(1) {
    %op = pdl.operation "mid.getter_def"
    pdl.rewrite %op {
      pdl.apply_native_rewrite "getter"(%op : !pdl.operation)
    }
  }
  pdl.pattern @Setter : benefit(1) {
    %op = pdl.operation "mid.setter_def"
    pdl.rewrite %op {
      pdl.apply_native_rewrite "setter"(%op : !pdl.operation)
    }
  }
  pdl.pattern @HiddenRegion : benefit(1) {
    %input = pdl.operand
    %type = pdl.type
    %op = pdl.operation "mid.get_hidden_region"(%input : !pdl.value) -> (%type : !pdl.type)
    pdl.rewrite %op {
      pdl.apply_native_rewrite "hidden_region"(%op : !pdl.operation)
    }
  }
}
