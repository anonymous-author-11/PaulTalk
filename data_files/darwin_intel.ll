; Intel macOS selects the 64-bit-inode ABI through these suffixed libc symbols.
declare i32 @"lstat$INODE64"(ptr nocapture readonly, ptr nocapture writeonly) nounwind
declare ptr @"opendir$INODE64"(ptr nocapture readonly) nounwind
declare ptr @"readdir$INODE64"(ptr) nounwind

define hidden i32 @ptalk_lstat(ptr nocapture readonly %path, ptr nocapture writeonly %status) alwaysinline nounwind {
  %result = call i32 @"lstat$INODE64"(ptr %path, ptr %status)
  ret i32 %result
}

define hidden ptr @ptalk_opendir(ptr nocapture readonly %path) alwaysinline nounwind {
  %result = call ptr @"opendir$INODE64"(ptr %path)
  ret ptr %result
}

define hidden ptr @ptalk_readdir(ptr %directory) alwaysinline nounwind {
  %result = call ptr @"readdir$INODE64"(ptr %directory)
  ret ptr %result
}
