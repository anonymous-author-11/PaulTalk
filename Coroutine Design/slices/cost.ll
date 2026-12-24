; Isolate what the backend must emit for the LLVM intrinsic alone.
declare i32 @llvm.eh.sjlj.setjmp(ptr)
declare void @llvm.eh.unwind.init()

define i32 @save(ptr %point) "frame-pointer"="all" {
  %value = call i32 @llvm.eh.sjlj.setjmp(ptr nocapture %point) memory(argmem: write, inaccessiblemem: readwrite)
  ret i32 %value
}

define i32 @preserve(ptr %point) "frame-pointer"="all" {
  %value = call i32 @llvm.eh.sjlj.setjmp(ptr nocapture %point) memory(argmem: write, inaccessiblemem: readwrite)
  call void @llvm.eh.unwind.init()
  ret i32 %value
}

; An entry thunk always jumps back to the waiting caller. The caller
; already saved its live registers at its own checkpoint.
declare void @llvm.eh.sjlj.longjmp(ptr) noreturn
define preserve_nonecc void @transfer(ptr %point, ptr %caller) noreturn nounwind "frame-pointer"="all" {
  %value = call i32 @llvm.eh.sjlj.setjmp(ptr nocapture %point) memory(argmem: write)
  call void @llvm.eh.unwind.init()
  call void @llvm.eh.sjlj.longjmp(ptr %caller)
  unreachable
}
