define i32 @checked_read({ ptr } %buffer) noinline {
  %data = extractvalue { ptr } %buffer, 0
  %value = load i32, ptr %data
  ret i32 %value
}
define void @check_regions(i32 %stage) { ret void }
