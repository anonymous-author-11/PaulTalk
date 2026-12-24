; Apple Silicon uses the ordinary libc symbols for the 64-bit-inode ABI.
declare i32 @lstat(ptr nocapture readonly, ptr nocapture writeonly) nounwind
declare ptr @opendir(ptr nocapture readonly) nounwind
declare ptr @readdir(ptr) nounwind

define hidden i32 @ptalk_lstat(ptr nocapture readonly %path, ptr nocapture writeonly %status) alwaysinline nounwind {
  %result = call i32 @lstat(ptr %path, ptr %status)
  ret i32 %result
}

define hidden ptr @ptalk_opendir(ptr nocapture readonly %path) alwaysinline nounwind {
  %result = call ptr @opendir(ptr %path)
  ret ptr %result
}

define hidden ptr @ptalk_readdir(ptr %directory) alwaysinline nounwind {
  %result = call ptr @readdir(ptr %directory)
  ret ptr %result
}
