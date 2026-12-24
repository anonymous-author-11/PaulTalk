; Link the shutdown check only into tests using the region runtime.
declare i32 @atexit(ptr)
define internal void @register_audit() {
  %status = call i32 @atexit(ptr @report_audit)
  ret void
}

@audit_format = private constant [24 x i8] c"\0APTALK_AUDIT %lld %lld\0A\00"
define internal void @report_audit() {
  %result = call { i64, i64 } @test_region_audit()
  %live = extractvalue { i64, i64 } %result, 0
  %valid = extractvalue { i64, i64 } %result, 1
  call i32 (ptr, ...) @printf(ptr @audit_format, i64 %live, i64 %valid)
  ret void
}
