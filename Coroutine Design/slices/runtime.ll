; A checkpoint is enough to return while its stack is resident.
; Only a displaced stack needs an image.
; The first three words are LLVM's SJLJ context (frame, instruction, stack).
%Block = type { ptr, i64, i64 }
%Checkpoint = type { ptr, ptr, ptr, %Block }
%Cleanup = type { ptr, ptr, ptr }
; Code and receiver travel together. A lexical binding pairs that value
; with the precise delimiter to which it can return.
%Handler = type { ptr, ptr }
%Binding = type { ptr, %Handler }
; Checkpoint, stack limit, waiting caller, live cleanups, reply slot
; and width, owner, entry, allocation size, parked cleanups, delimiter.
; Before launch the limit is null and entry is the function to run.
; Launch sets the limit and replaces the function with its stack address.
; The live head belongs to the handler. A saved slice owns the parked
; head instead, until the next resumption or cancellation.
; The compiler's typed argument and handler record immediately follows.
%Prompt = type { %Checkpoint, ptr, ptr, ptr, ptr, i64, ptr, ptr, i64, ptr, %Cleanup }
@cleanups = internal thread_local global ptr null

; Supplied by the compiler alongside the target data layout.
@coroutine_home = external hidden constant i64

declare ptr @llvm.localaddress() speculatable mustprogress nocallback nofree nosync nounwind willreturn memory(none)
; Within a fixed PaulTalk frame the stack pointer is invariant. The
; restoration helper has its own dynamic allocation and reads it separately.
declare ptr @llvm.stacksave.p0()
declare i1 @llvm.is.constant.i1(i1)
; Saving an IP writes the checkpoint. The resumed edge below accounts for
; changes to ordinary memory. An outgoing jump must keep published stores.
declare i32 @llvm.eh.sjlj.setjmp(ptr nocapture) nounwind
declare void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24)) noreturn nounwind
declare void @llvm.eh.unwind.init()
declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1 immarg)
declare noalias ptr @Allocate(ptr nocapture nofree, i64) nofree nounwind willreturn
    memory(argmem: readwrite, inaccessiblemem: readwrite)
    allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
declare void @ReserveStackImage(ptr nocapture, ptr nocapture writeonly, i64) nounwind
declare void @RecycleStackImage(ptr nocapture, ptr, i64) nounwind
declare noalias nonnull ptr @CreateBoundRegion(ptr) nounwind willreturn
    memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region"
declare void @TryRemoveRegion(ptr)
declare void @HoldLocalRegion(ptr)
declare i64 @RegionGeneration(ptr)
declare void @ReleaseInput(ptr, i64)
declare void @CollectInputs()

; All temporary storage belongs to the destination region. Dropped
; continuations require no notification. A completed one can return its
; space early, using the same facility as a saved stack.
define internal ptr @reserve(ptr %owner, ptr %block, i64 %bytes) alwaysinline {
  %capacity = getelementptr %Block, ptr %block, i32 0, i32 2
  %room = load i64, ptr %capacity
  %fits = icmp ule i64 %bytes, %room
  br i1 %fits, label %ready, label %grow
grow:
  call void @recycle(ptr %owner, ptr %block)
  store %Block zeroinitializer, ptr %block
  call void @ReserveStackImage(ptr %owner, ptr %block, i64 %bytes)
  %reuse = load ptr, ptr %block
  %empty = icmp eq ptr %reuse, null
  br i1 %empty, label %allocate, label %ready
allocate:
  %new = call ptr @Allocate(ptr %owner, i64 %bytes)
  store i64 %bytes, ptr %capacity
  store ptr %new, ptr %block
  br label %ready
ready:
  %result = load ptr, ptr %block
  ret ptr %result
}

define internal void @recycle(ptr %owner, ptr %block) alwaysinline {
  %data = load ptr, ptr %block
  %empty = icmp eq ptr %data, null
  br i1 %empty, label %done, label %give
give:
  %slot = getelementptr %Block, ptr %block, i32 0, i32 2
  %size = load i64, ptr %slot
  call void @RecycleStackImage(ptr %owner, ptr %data, i64 %size)
  br label %done
done:
  ret void
}

define hidden ptr @EffectRegion(ptr nocapture readonly %prompt) alwaysinline nounwind willreturn memory(argmem: read) {
  %slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 6
  %region = load ptr, ptr %slot, !tbaa !4
  ret ptr %region
}

define ptr @arguments(ptr %prompt) alwaysinline nounwind willreturn memory(none) {
  %args = getelementptr %Prompt, ptr %prompt, i32 1
  ret ptr %args
}

define i64 @saved_bytes(ptr nocapture readonly %prompt) nounwind willreturn memory(argmem: read) {
  %slot = getelementptr %Checkpoint, ptr %prompt, i32 0, i32 3, i32 1
  %size = load i64, ptr %slot
  ret i64 %size
}

; The region hands out disjoint records. A reused record becomes available
; only after its last caller has left. Keep the free-list links private.
define internal noalias ptr @acquire(ptr %region, i64 %bytes) noinline nounwind {
  %header = ptrtoint ptr getelementptr (%Prompt, ptr null, i32 1) to i64
  %total = add i64 %header, %bytes
  %block = alloca %Block
  store %Block zeroinitializer, ptr %block
  %prompt = call ptr @reserve(ptr %region, ptr %block, i64 %total)
  %size = getelementptr %Block, ptr %block, i32 0, i32 2
  %capacity = load i64, ptr %size
  %length = getelementptr %Prompt, ptr %prompt, i32 0, i32 8
  store i64 %capacity, ptr %length, !tbaa !4
  ret ptr %prompt
}

define hidden noalias ptr @prepare(ptr %region, ptr %function, i64 %bytes) alwaysinline nounwind {
  %prompt = call noalias ptr @acquire(ptr %region, i64 %bytes)
  %image = getelementptr %Checkpoint, ptr %prompt, i32 0, i32 3
  %end = getelementptr %Prompt, ptr %prompt, i32 0, i32 1
  %slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 2
  %offer = getelementptr %Prompt, ptr %prompt, i32 0, i32 3
  %owner = getelementptr %Prompt, ptr %prompt, i32 0, i32 6
  %entry = getelementptr %Prompt, ptr %prompt, i32 0, i32 7
  %pending = getelementptr %Prompt, ptr %prompt, i32 0, i32 9
  store %Block zeroinitializer, ptr %image
  store ptr null, ptr %end, !tbaa !4
  store ptr null, ptr %slot, !tbaa !4
  store ptr null, ptr %offer, !tbaa !4
  store ptr %region, ptr %owner, !tbaa !4
  store ptr %function, ptr %entry, !tbaa !4
  store ptr null, ptr %pending, !tbaa !4
  ret ptr %prompt
}

; Only indirect calls have to capture the function value.
define hidden noalias ptr @bind_body(ptr %region, ptr %entry, ptr %function, ptr nocapture readonly %args, i64 %bytes) alwaysinline nounwind {
  %total = add i64 %bytes, ptrtoint (ptr getelementptr (ptr, ptr null, i32 1) to i64)
  %prompt = call noalias ptr @prepare(ptr %region, ptr %entry, i64 %total)
  %bound = call ptr @arguments(ptr %prompt)
  store ptr %function, ptr %bound
  %dest = getelementptr ptr, ptr %bound, i32 1
  call void @llvm.memcpy.p0.p0.i64(ptr %dest, ptr %args, i64 %bytes, i1 false)
  ret ptr %prompt
}

define noalias ptr @defer(ptr %region, ptr %function, ptr nocapture readonly %args, i64 %bytes) alwaysinline nounwind {
  %prompt = call ptr @bind_body(ptr %region, ptr @enter, ptr %function, ptr %args, i64 %bytes)
  ret ptr %prompt
}

define internal void @dispose(ptr %prompt) {
  %slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 8
  %size = load i64, ptr %slot, !tbaa !4
  %region = call ptr @EffectRegion(ptr %prompt)
  %image = getelementptr %Checkpoint, ptr %prompt, i32 0, i32 3
  call void @recycle(ptr %region, ptr %image)
  call void @RecycleStackImage(ptr %region, ptr %prompt, i64 %size)
  ret void
}

; Capture in the frame that will receive control when the other side returns.
define internal i1 @checkpoint(ptr %point, ptr %sp) alwaysinline {
  %frame = call ptr @llvm.localaddress()
  %stack = getelementptr %Checkpoint, ptr %point, i32 0, i32 2
  store ptr %frame, ptr %point
  store ptr %sp, ptr %stack
  %code = call i32 @llvm.eh.sjlj.setjmp(ptr nocapture %point) memory(argmem: write), !tbaa !3
  %first = icmp eq i32 %code, 0
  br i1 %first, label %initial, label %resumed, !prof !5
initial:
  ret i1 true
resumed:
  ; Registers and reachable memory may have changed during the other call.
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(write, inaccessiblemem: readwrite)
  ret i1 false
}

define internal i64 @distance(ptr %end, ptr %start) alwaysinline nounwind willreturn memory(none) {
  %a = ptrtoint ptr %end to i64
  %b = ptrtoint ptr %start to i64
  %bytes = sub i64 %a, %b
  ret i64 %bytes
}

define internal void @copy_out(ptr %point, ptr %image, i64 %bytes) alwaysinline {
  %stack = getelementptr %Checkpoint, ptr %point, i32 0, i32 2
  %sp = load ptr, ptr %stack
  %data = getelementptr %Checkpoint, ptr %point, i32 0, i32 3
  %length = getelementptr %Block, ptr %data, i32 0, i32 1
  store ptr %image, ptr %data
  store i64 %bytes, ptr %length
  call void @llvm.memcpy.p0.p0.i64(ptr %image, ptr %sp, i64 %bytes, i1 false)
  ret void
}

; The destination can cover this function's own spills. Start the copy in
; a fresh frame below both the active and the restored stack.
define internal void @restore(ptr %point) noinline noreturn {
  %stack = getelementptr %Checkpoint, ptr %point, i32 0, i32 2
  %sp = load ptr, ptr %stack
  %here = call ptr @llvm.stacksave.p0()
  %gap = call i64 @distance(ptr %here, ptr %sp)
  %below = icmp ult ptr %sp, %here
  %space = select i1 %below, i64 %gap, i64 0
  %extent = add i64 %space, 1
  %floor = alloca i8, i64 %extent
  store volatile i8 0, ptr %floor
  notail call void @copy_in(ptr %point, ptr %sp)
  unreachable
}

define internal void @copy_in(ptr %point, ptr %sp) noinline noreturn {
  %data = getelementptr %Checkpoint, ptr %point, i32 0, i32 3
  %length = getelementptr %Block, ptr %data, i32 0, i32 1
  %image = load ptr, ptr %data
  %bytes = load i64, ptr %length
  call void @llvm.memcpy.p0.p0.i64(ptr %sp, ptr %image, i64 %bytes, i1 false)
  call void @llvm.eh.sjlj.longjmp(ptr %point) nomerge memory(read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
}

; A caller's backup is fixed when it starts waiting. Keep that decision
; with the caller even if the handler installs a different waiter.
define internal i1 @displaced(ptr nocapture readonly %caller) alwaysinline nounwind willreturn memory(argmem: read) {
  %data = getelementptr %Checkpoint, ptr %caller, i32 0, i32 3
  %image = load ptr, ptr %data, !tbaa !4
  %copied = icmp ne ptr %image, null
  ret i1 %copied
}

define internal void @return_to(ptr %caller, i1 %copied) alwaysinline noreturn {
  br i1 %copied, label %copy, label %jump
copy:
  call void @restore(ptr %caller)
  unreachable
jump:
  call void @llvm.eh.sjlj.longjmp(ptr %caller) nomerge memory(read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
}

; A deeper caller must survive the resumed computation, which can grow
; arbitrarily far below its original stack pointer.
define internal ptr @protect(ptr %caller, ptr %sp, ptr %top, ptr %region) noinline {
  %bytes = call i64 @distance(ptr %top, ptr %sp)
  %header = ptrtoint ptr getelementptr (%Checkpoint, ptr null, i32 1) to i64
  %total = add i64 %header, %bytes
  %slot = getelementptr %Checkpoint, ptr %caller, i32 0, i32 3
  store %Block zeroinitializer, ptr %slot
  %backup = call ptr @reserve(ptr %region, ptr %slot, i64 %total)
  %image = getelementptr %Checkpoint, ptr %backup, i32 1
  call void @llvm.memcpy.p0.p0.i64(ptr %backup, ptr %caller, i64 %header, i1 false)
  call void @copy_out(ptr %backup, ptr %image, i64 %bytes)
  ret ptr %backup
}

define internal ptr @limit(ptr %sp) alwaysinline nounwind willreturn memory(none) {
  %home = load i64, ptr @coroutine_home
  %end = getelementptr i8, ptr %sp, i64 %home
  ret ptr %end
}

; Translate a slot in the original stack to the same slot in the saved
; copy. Region references and still-resident stack addresses pass through.
define internal ptr @saved(ptr nocapture readonly %prompt, ptr %address) alwaysinline nounwind willreturn memory(argmem: read) {
  %resident = getelementptr %Prompt, ptr %prompt, i32 0, i32 3
  %offer = load ptr, ptr %resident, !tbaa !4
  %parked = icmp eq ptr %offer, null
  %start = getelementptr %Checkpoint, ptr %prompt, i32 0, i32 2
  %sp = load ptr, ptr %start
  %end = getelementptr %Prompt, ptr %prompt, i32 0, i32 1
  %top = load ptr, ptr %end, !tbaa !4
  %low = icmp uge ptr %address, %sp
  %high = icmp ult ptr %address, %top
  %inside = and i1 %low, %high
  %copy = and i1 %inside, %parked
  %slot = getelementptr %Checkpoint, ptr %prompt, i32 0, i32 3
  %image = load ptr, ptr %slot
  %offset = call i64 @distance(ptr %address, ptr %sp)
  %source = getelementptr i8, ptr %image, i64 %offset
  %result = select i1 %copy, ptr %source, ptr %address
  ret ptr %result
}

define internal void @park(ptr %prompt, ptr %head) noinline {
  %pending = getelementptr %Prompt, ptr %prompt, i32 0, i32 9
  %active = getelementptr %Prompt, ptr %prompt, i32 0, i32 3
  store ptr %head, ptr %pending, !tbaa !4
  store ptr null, ptr %active, !tbaa !4
  %end = getelementptr %Prompt, ptr %prompt, i32 0, i32 1
  %data = getelementptr %Checkpoint, ptr %prompt, i32 0, i32 3
  %stack = getelementptr %Checkpoint, ptr %prompt, i32 0, i32 2
  %sp = load ptr, ptr %stack
  %top = load ptr, ptr %end, !tbaa !4
  %size = call i64 @distance(ptr %top, ptr %sp)
  %region = call ptr @EffectRegion(ptr %prompt)
  %image = call ptr @reserve(ptr %region, ptr %data, i64 %size)
  call void @copy_out(ptr %prompt, ptr %image, i64 %size)
  ret void
}

; The suspension site provides the destination for its statically typed
; reply. It can be a scalar, a reference or an arbitrarily wide value.
define void @perform(ptr nocapture readonly %binding, ptr %arg, ptr %dest, i64 %size) alwaysinline "frame-pointer"="all" {
  %prompt = load ptr, ptr %binding
  %method = getelementptr %Binding, ptr %binding, i32 0, i32 1, i32 0
  %object = getelementptr %Binding, ptr %binding, i32 0, i32 1, i32 1
  %handler = load ptr, ptr %method
  %receiver = load ptr, ptr %object
  call void @suspend(ptr %prompt, ptr %handler, ptr %receiver, ptr %arg, ptr %dest, i64 %size)
  ret void
}

define void @suspend(ptr %prompt, ptr %handler, ptr %receiver, ptr %arg, ptr %dest, i64 %size) alwaysinline "frame-pointer"="all" {
  ; The resumption writes through this pointer. Publish it before the
  ; checkpoint so LLVM sees the reply slot on both return paths.
  %reply = getelementptr %Prompt, ptr %prompt, i32 0, i32 4
  %width = getelementptr %Prompt, ptr %prompt, i32 0, i32 5
  store ptr %dest, ptr %reply, !tbaa !4
  store i64 %size, ptr %width, !tbaa !4
  ; Even a body without resources has the delimiter at the end of its list.
  %head = load ptr, ptr @cleanups, !tbaa !8, !nonnull !10
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %initial = call i1 @checkpoint(ptr %prompt, ptr %sp)
  br i1 %initial, label %invoke, label %resumed, !prof !5
invoke:
  ; Only the handler needs the old caller. The resumed body can have a
  ; different caller and gets it from the prompt when it next yields.
  %slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 2
  %live = getelementptr %Prompt, ptr %prompt, i32 0, i32 3
  %caller = load ptr, ptr %slot, !tbaa !4
  %copied = call i1 @displaced(ptr %caller)
  %boundary = getelementptr %Prompt, ptr %prompt, i32 0, i32 10
  %parent = load ptr, ptr %boundary, !tbaa !4
  %length = getelementptr %Prompt, ptr %prompt, i32 0, i32 8
  %capacity = load i64, ptr %length, !tbaa !4
  %owned = icmp ne i64 %capacity, 0
  store ptr %parent, ptr @cleanups, !tbaa !8
  store ptr %head, ptr %live, !tbaa !4
  ; Expose the handler adapter before LLVM classifies the terminating
  ; jump as a cold exit. An indirect call still works when it is opaque.
  call void %handler(ptr %receiver, ptr %prompt, ptr %arg) alwaysinline
  ; An unconsumed scoped continuation simply expires here.
  br i1 %owned, label %check, label %leave
check:
  %active = load ptr, ptr %live, !tbaa !4
  %pending = icmp ne ptr %active, null
  br i1 %pending, label %save, label %leave
save:
  call void @park(ptr %prompt, ptr %head)
  br label %leave
leave:
  call void @return_to(ptr %caller, i1 %copied)
  unreachable
resumed:
  ; The lexical cleanup chain belongs to this continuation. Its caller
  ; supplies only the link outside the delimiter.
  store ptr %head, ptr @cleanups, !tbaa !8
  ret void
}

; A begin scope whose handlers cannot retain their continuation can own
; its prompt directly. Opaque handlers can still resume through C frames.
define void @scope(ptr %owner, ptr %function, ptr %args) alwaysinline "frame-pointer"="all" {
  %prompt = alloca %Prompt, align 16
  %caller = alloca %Checkpoint, align 16
  %parent = load ptr, ptr @cleanups, !tbaa !8
  ; Publish the borrowed inputs on the boundary before the checkpoint.
  ; They can be modified by the body on the way back to the caller.
  %boundary = getelementptr %Prompt, ptr %prompt, i32 0, i32 10
  call void @push(ptr %boundary, ptr @end_scope, ptr %args)
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %first = call i1 @checkpoint(ptr %caller, ptr %sp)
  br i1 %first, label %body, label %back, !prof !5
body:
  %data = getelementptr %Checkpoint, ptr %caller, i32 0, i32 3
  %region = getelementptr %Prompt, ptr %prompt, i32 0, i32 6
  %size = getelementptr %Prompt, ptr %prompt, i32 0, i32 8
  store ptr null, ptr %data, !tbaa !4
  store ptr %owner, ptr %region, !tbaa !4
  store i64 0, ptr %size, !tbaa !4
  %limit = call ptr @limit(ptr %sp)
  call void @install(ptr %prompt, ptr %caller, ptr %limit)
  call void @begin_body(ptr %prompt)
  ; The begin body is a lexical block of its caller.
  call void %function(ptr %prompt, ptr %args) alwaysinline
  call void @complete(ptr %prompt)
  unreachable
back:
  store ptr %parent, ptr @cleanups, !tbaa !8
  ret void
}

; Ending a lexical scope drops the link. Its caller owns the storage.
define internal void @end_scope(ptr %args) {
  ret void
}

define internal void @install(ptr %prompt, ptr %caller, ptr %limit) alwaysinline {
  %end = getelementptr %Prompt, ptr %prompt, i32 0, i32 1
  %slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 2
  store ptr %limit, ptr %end, !tbaa !4
  store ptr %caller, ptr %slot, !tbaa !4
  ret void
}

; A deferred entry is one native frame below the caller that started it.
; Its upper bound is needed for copying, but a handler inlined into the
; entry itself can resume without displacing any of the caller's frames.
define hidden void @begin_body(ptr %prompt) alwaysinline {
  %base = getelementptr %Prompt, ptr %prompt, i32 0, i32 7
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  store ptr %sp, ptr %base, !tbaa !4
  ret void
}

define void @invoke(ptr %prompt, ptr %input) alwaysinline "frame-pointer"="all" {
  %resident = getelementptr %Prompt, ptr %prompt, i32 0, i32 3
  %offer = load ptr, ptr %resident, !tbaa !4
  %live = icmp ne ptr %offer, null
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %base = getelementptr %Prompt, ptr %prompt, i32 0, i32 7
  %origin = load ptr, ptr %base, !tbaa !4
  %same = icmp eq ptr %origin, %sp
  %known = call i1 @llvm.is.constant.i1(i1 %same)
  %local = and i1 %known, %same
  %direct = and i1 %live, %local
  br i1 %direct, label %resume, label %other
resume:
  ; The body and its waiting handler share a frame. Nothing is displaced.
  call void @call(ptr %prompt, ptr %input, ptr null, i1 false)
  ret void
other:
  call void @dispatch(ptr %prompt, ptr %input)
  ret void
}

define internal void @dispatch(ptr %prompt, ptr %input) noinline "frame-pointer"="all" {
  %end = getelementptr %Prompt, ptr %prompt, i32 0, i32 1
  %top = load ptr, ptr %end, !tbaa !4
  %fresh = icmp eq ptr %top, null
  call void @call(ptr %prompt, ptr %input, ptr %top, i1 %fresh)
  ret void
}

; The same caller frame receives both a first yield and a subsequent one.
define internal void @call(ptr %prompt, ptr %input, ptr %top, i1 %fresh) alwaysinline {
  %caller = alloca %Checkpoint, align 16
  %data = getelementptr %Checkpoint, ptr %caller, i32 0, i32 3
  store ptr null, ptr %data, !tbaa !4
  %parent = load ptr, ptr @cleanups, !tbaa !8
  %slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 2
  %previous = load ptr, ptr %slot, !tbaa !4
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %limit = call ptr @limit(ptr %sp)
  %overlap = icmp ugt ptr %top, %limit
  %first = call i1 @checkpoint(ptr %caller, ptr %sp)
  br i1 %first, label %prepare, label %back, !prof !5
prepare:
  %boundary = getelementptr %Prompt, ptr %prompt, i32 0, i32 10
  br i1 %fresh, label %start, label %resume
start:
  %entry = getelementptr %Prompt, ptr %prompt, i32 0, i32 7
  %function = load ptr, ptr %entry, !tbaa !4
  call void @install(ptr %prompt, ptr %caller, ptr %limit)
  call void @push(ptr %boundary, ptr @dispose, ptr %prompt)
  ; Entry never returns normally. The current caller's checkpoint
  ; already protects registers live across the transfer.
  %args = call ptr @arguments(ptr %prompt)
  notail call preserve_nonecc void %function(ptr %prompt, ptr %args) noinline noreturn
  unreachable
resume:
  %resident = getelementptr %Prompt, ptr %prompt, i32 0, i32 3
  %offer = load ptr, ptr %resident, !tbaa !4
  %live = icmp ne ptr %offer, null
  store ptr %parent, ptr %boundary
  %width = getelementptr %Prompt, ptr %prompt, i32 0, i32 5
  %size = load i64, ptr %width, !tbaa !4
  %empty = icmp eq i64 %size, 0
  br i1 %empty, label %route, label %send
send:
  %reply = getelementptr %Prompt, ptr %prompt, i32 0, i32 4
  %address = load ptr, ptr %reply, !tbaa !4
  %dest = call ptr @saved(ptr %prompt, ptr %address)
  call void @llvm.memcpy.p0.p0.i64(ptr %dest, ptr %input, i64 %size, i1 false)
  br label %route
route:
  br i1 %overlap, label %backup, label %run
backup:
  %region = call ptr @EffectRegion(ptr %prompt)
  %other = call ptr @protect(ptr %caller, ptr %sp, ptr %top, ptr %region)
  br label %run
run:
  %target = phi ptr [ %other, %backup ], [ %caller, %route ]
  store ptr %target, ptr %slot, !tbaa !4
  br i1 %live, label %jump, label %copy
copy:
  %parked = getelementptr %Prompt, ptr %prompt, i32 0, i32 9
  store ptr null, ptr %parked, !tbaa !4
  call void @restore(ptr %prompt)
  unreachable
jump:
  call void @llvm.eh.sjlj.longjmp(ptr %prompt) nomerge memory(read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
back:
  store ptr %parent, ptr @cleanups, !tbaa !8
  br i1 %overlap, label %reclaim, label %returned
reclaim:
  %owner = call ptr @EffectRegion(ptr %prompt)
  call void @recycle(ptr %owner, ptr %data)
  br label %returned
returned:
  ; A handler can consume several successive offers before returning.
  ; Mark consumption on the path back so the handler can see it even
  ; after restoration. Only the last caller can give back the storage.
  %active = getelementptr %Prompt, ptr %prompt, i32 0, i32 3
  store ptr null, ptr %active, !tbaa !4
  store ptr %previous, ptr %slot, !tbaa !4
  %outer = icmp eq ptr %previous, null
  br i1 %outer, label %check, label %exit
check:
  %pending_slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 9
  %state = load ptr, ptr %pending_slot, !tbaa !4
  %finished = icmp eq ptr %state, null
  br i1 %finished, label %release, label %exit
release:
  call void @dispose(ptr %prompt)
  br label %exit
exit:
  ret void
}

define internal preserve_nonecc void @enter(ptr %prompt, ptr %bound) noinline noreturn {
  call void @begin_body(ptr %prompt)
  %function = load ptr, ptr %bound
  %args = getelementptr ptr, ptr %bound, i32 1
  call void %function(ptr %prompt, ptr %args)
  ; A normal return has already exited all lexical taking scopes.
  call void @complete(ptr %prompt)
  unreachable
}

; Each taking scope supplies one stack record. Pop before calling release,
; since release can itself suspend or exit through another delimiter.
define void @push(ptr %node, ptr %release, ptr %value) alwaysinline {
  %previous = load ptr, ptr @cleanups, !tbaa !8
  %action = getelementptr %Cleanup, ptr %node, i32 0, i32 1
  %payload = getelementptr %Cleanup, ptr %node, i32 0, i32 2
  store ptr %previous, ptr %node
  store ptr %release, ptr %action
  store ptr %value, ptr %payload
  store ptr %node, ptr @cleanups, !tbaa !8
  ret void
}

define void @pop() alwaysinline {
  %node = load ptr, ptr @cleanups, !tbaa !8
  %previous = load ptr, ptr %node
  %action = getelementptr %Cleanup, ptr %node, i32 0, i32 1
  %payload = getelementptr %Cleanup, ptr %node, i32 0, i32 2
  %release = load ptr, ptr %action
  %value = load ptr, ptr %payload
  store ptr %previous, ptr @cleanups, !tbaa !8
  call void %release(ptr %value)
  ret void
}

; A routine that needs an independent local region registers it with
; its owner and puts its ordinary lexical exit on the same cleanup chain.
define ptr @local_region(ptr %node, ptr %bucket) alwaysinline {
  %region = call ptr @CreateBoundRegion(ptr %bucket)
  call void @push(ptr %node, ptr @TryRemoveRegion, ptr %region)
  ret ptr %region
}

; A handler may keep using a borrowed argument after cancelling its
; continuation. Its hold ends when the handler exits, including by abort.
define void @borrow(ptr %node, ptr %region) alwaysinline {
  call void @HoldLocalRegion(ptr %region)
  call void @push(ptr %node, ptr @release_input, ptr %region)
  ret void
}

define internal void @release_input(ptr %region) {
  %generation = call i64 @RegionGeneration(ptr %region)
  call void @ReleaseInput(ptr %region, i64 %generation)
  call void @CollectInputs()
  ret void
}

define internal void @drain(ptr %limit) alwaysinline {
entry:
  br label %next
next:
  %head = load ptr, ptr @cleanups, !tbaa !8
  %empty = icmp eq ptr %head, %limit
  br i1 %empty, label %done, label %release
release:
  call void @pop()
  br label %next
done:
  ret void
}

; An early exit still owns the scopes between here and the delimiter.
define void @finish(ptr %prompt) noreturn {
  %limit = getelementptr %Prompt, ptr %prompt, i32 0, i32 10
  call void @drain(ptr %limit)
  call void @complete(ptr %prompt)
  unreachable
}

define hidden void @complete(ptr %prompt) alwaysinline noreturn {
  %slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 2
  %caller = load ptr, ptr %slot, !tbaa !4
  %copied = call i1 @displaced(ptr %caller)
  call void @return_to(ptr %caller, i1 %copied)
  unreachable
}

; Cancellation consumes the continuation. Relink its records in place,
; translating stack addresses before release can suspend or abort.
define void @cancel(ptr %prompt) {
entry:
  %limit = getelementptr %Prompt, ptr %prompt, i32 0, i32 1
  %top = load ptr, ptr %limit, !tbaa !4
  %fresh = icmp eq ptr %top, null
  br i1 %fresh, label %unused, label %suspended
unused:
  call void @dispose(ptr %prompt)
  ret void
suspended:
  %end = getelementptr %Prompt, ptr %prompt, i32 0, i32 10
  %pending = getelementptr %Prompt, ptr %prompt, i32 0, i32 9
  %parent = load ptr, ptr @cleanups, !tbaa !8
  %slot = getelementptr %Prompt, ptr %prompt, i32 0, i32 2
  %resident = getelementptr %Prompt, ptr %prompt, i32 0, i32 3
  %offer = load ptr, ptr %resident
  %live = icmp ne ptr %offer, null
  br i1 %live, label %attach, label %parked
parked:
  %saved_head = load ptr, ptr %pending
  store ptr null, ptr %pending
  %waiting = load ptr, ptr %slot
  %alone = icmp eq ptr %waiting, null
  br i1 %alone, label %own, label %attach
own:
  call void @push(ptr %end, ptr @dispose, ptr %prompt)
  br label %attach
attach:
  %first = phi ptr [ %offer, %suspended ], [ %saved_head, %parked ], [ %saved_head, %own ]
  %base = load ptr, ptr @cleanups, !tbaa !8
  br label %link
link:
  %original = phi ptr [ %first, %attach ], [ %next, %relink ]
  %tail = phi ptr [ @cleanups, %attach ], [ %source, %relink ]
  %done = icmp eq ptr %original, %end
  br i1 %done, label %release, label %relink
relink:
  %source = call ptr @saved(ptr %prompt, ptr %original)
  %next = load ptr, ptr %source
  %payload = getelementptr %Cleanup, ptr %source, i32 0, i32 2
  %arg = load ptr, ptr %payload
  %saved = call ptr @saved(ptr %prompt, ptr %arg)
  store ptr %saved, ptr %payload
  store ptr %source, ptr %tail
  br label %link
release:
  store ptr %base, ptr %tail
  store ptr null, ptr %resident, !tbaa !4
  call void @drain(ptr %parent)
  ret void
}

; SJLJ saves the instruction pointer in word one. It cannot overwrite the
; entry function, reply or delimiter data beside the checkpoint.
; Share the frontend's root so a store to an object or buffer cannot
; appear to change the stack limit or replace the current continuation.
!0 = !{!"coroutine memory"}
!1 = !{!"instruction pointer", !0, i64 0}
!2 = !{!"prompt fields", !0, i64 0}
!3 = !{!1, !1, i64 0}
!4 = !{!2, !2, i64 0}
; The paths ending in a jump are the ordinary first visits. A resumed
; checkpoint takes each edge once.
!5 = !{!"branch_weights", i32 1, i32 1}
; Every landing restores its own cleanup head before running user code.
; A transfer can observe the records but never the outgoing TLS pointer.
; Keep this distinction independent of all other PaulTalk memory classes.
!6 = !{!"observable", !11, i64 0}
!7 = !{!6, !6, i64 0}
!8 = !{!9, !9, i64 0}
!9 = !{!"cleanup head", !11, i64 0}
!10 = !{}
!11 = !{!"slice transfers"}
