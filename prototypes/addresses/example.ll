; Literal structs have the same LLVM type as a lowered PaulTalk reference.
; Component 2 carries the test value. Component 3 selects the vtable view.
@field = global { ptr, ptr, i64, i32, i32 } { ptr null, ptr null, i64 7, i32 0, i32 0 }

define { ptr, ptr, i64, i32, i32 } @make(i64 %id) {
  %x = insertvalue { ptr, ptr, i64, i32, i32 } zeroinitializer, i64 %id, 2
  ret { ptr, ptr, i64, i32, i32 } %x
}

define { ptr, ptr, i64, i32, i32 } @forward(i64 %id) {
  %x = call { ptr, ptr, i64, i32, i32 } @make(i64 %id)
  ret { ptr, ptr, i64, i32, i32 } %x
}

define i64 @read({ ptr, ptr, i64, i32, i32 } %a, { ptr, ptr, i64, i32, i32 } %b, ptr %context) {
  %first = extractvalue { ptr, ptr, i64, i32, i32 } %a, 2
  %second = extractvalue { ptr, ptr, i64, i32, i32 } %b, 2
  %view = extractvalue { ptr, ptr, i64, i32, i32 } %a, 3
  %other = extractvalue { ptr, ptr, i64, i32, i32 } %b, 3
  %different = sub i32 %view, %other
  %offset = sext i32 %different to i64
  %sum = add i64 %first, %second
  %result = add i64 %sum, %offset
  ret i64 %result
}

define i64 @three_calls(i64 %id) {
  %x = call { ptr, ptr, i64, i32, i32 } @forward(i64 %id)
  %a = call i64 @read({ ptr, ptr, i64, i32, i32 } %x, { ptr, ptr, i64, i32, i32 } %x, ptr null)
  %b = call i64 @read({ ptr, ptr, i64, i32, i32 } %x, { ptr, ptr, i64, i32, i32 } %x, ptr null)
  %left = insertvalue { ptr, ptr, i64, i32, i32 } %x, i32 8, 3
  %right = insertvalue { ptr, ptr, i64, i32, i32 } %x, i32 3, 3
  %c = call i64 @read({ ptr, ptr, i64, i32, i32 } %left, { ptr, ptr, i64, i32, i32 } %right, ptr null)
  %ab = add i64 %a, %b
  %sum = add i64 %ab, %c
  ret i64 %sum
}

define { ptr, ptr, i64, i32, i32 } @replace(ptr %field, i64 %id) {
  %new = call { ptr, ptr, i64, i32, i32 } @make(i64 %id)
  store { ptr, ptr, i64, i32, i32 } %new, ptr %field
  ret { ptr, ptr, i64, i32, i32 } %new
}

define i32 @main() {
  %three = call i64 @three_calls(i64 6)
  %views = icmp eq i64 %three, 41

  ; The second argument changed the source of the first.
  %before = load { ptr, ptr, i64, i32, i32 }, ptr @field
  %after = call { ptr, ptr, i64, i32, i32 } @replace(ptr @field, i64 12)
  %field_value = call i64 @read({ ptr, ptr, i64, i32, i32 } %before, { ptr, ptr, i64, i32, i32 } %after, ptr null)
  %field_ok = icmp eq i64 %field_value, 19

  ; Even a local can be reassigned between evaluation and the call.
  %local = alloca { ptr, ptr, i64, i32, i32 }
  store { ptr, ptr, i64, i32, i32 } %before, ptr %local
  %saved = load { ptr, ptr, i64, i32, i32 }, ptr %local
  store { ptr, ptr, i64, i32, i32 } %after, ptr %local
  %current = load { ptr, ptr, i64, i32, i32 }, ptr %local
  %local_value = call i64 @read({ ptr, ptr, i64, i32, i32 } %saved, { ptr, ptr, i64, i32, i32 } %current, ptr null)
  %local_ok = icmp eq i64 %local_value, 19
  %ok = and i1 %field_ok, %local_ok
  %all = and i1 %ok, %views
  %status = select i1 %all, i32 0, i32 1
  ret i32 %status
}
