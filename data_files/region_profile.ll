source_filename = "region_profile.ll"

; Linked only for --profile-regions. Read the allocator's existing saved
; cursors. No accounting instructions are needed in the allocation path.
%RegionHeader = type { ptr, i64, i32, i32, ptr, ptr, ptr, ptr, ptr, i64, ptr, i64, ptr }
%RegionBlock = type { ptr, ptr, i64, ptr }
%Space = type { ptr, ptr, ptr }
%Segment = type { ptr, ptr, i64 }

declare ptr @RegionHeaderFromHandle(ptr)
declare ptr @RegionOf(ptr)
declare i32 @RegionId(ptr)
declare i64 @RegionGeneration(ptr)
declare ptr @MovableSpace(ptr, i32)
declare void @CompactRegion(ptr, ptr, i32, i32)
declare void @InitProjection(ptr, ptr, ptr, i64)
declare void @ProjectFields(ptr, ptr, ptr, ptr)
declare i64 @strlen(ptr)
declare i64 @llvm.usub.sat.i64(i64, i64)

; The prefix before the current block never changes in an ordinary region.
; Walk each overflow link just once in the lifetime of a slot.
%Usage = type { i64, ptr, i64 }
%Owner = type { i64, ptr }
%Visits = type { i64, i64 }
%History = type { %Usage, %Owner, %Visits }

; Allocate profiling data only for IDs observed by an instrumented routine.
@histories = internal global [65536 x ptr] zeroinitializer
declare noalias ptr @map_pages(i64)
declare void @abort() noreturn nounwind

define internal ptr @history(i32 %id) {
entry:
  %page = lshr i32 %id, 16
  %slot = getelementptr ptr, ptr @histories, i32 %page
  %saved = load ptr, ptr %slot
  %missing = icmp eq ptr %saved, null
  br i1 %missing, label %allocate, label %lookup
allocate:
  %bytes = ptrtoint ptr getelementptr (%History, ptr null, i32 65536) to i64
  %block = call ptr @map_pages(i64 %bytes)
  %failed = icmp eq ptr %block, null
  br i1 %failed, label %abort, label %save
abort:
  call void @abort()
  unreachable
save:
  store ptr %block, ptr %slot
  br label %lookup
lookup:
  %base = phi ptr [ %saved, %entry ], [ %block, %save ]
  %index = and i32 %id, 65535
  %record = getelementptr %History, ptr %base, i32 %index
  ret ptr %record
}

define internal i64 @RegionUsage(ptr %header) {
entry:
  %idp = getelementptr %RegionHeader, ptr %header, i32 0, i32 3
  %id = load i32, ptr %idp
  %genp = getelementptr %RegionHeader, ptr %header, i32 0, i32 1
  %generation = load i64, ptr %genp
  %list = getelementptr %RegionHeader, ptr %header, i32 0, i32 12
  %head = load ptr, ptr %list
  %slot = call ptr @history(i32 %id)
  %epoch = load i64, ptr %slot
  %same = icmp eq i64 %generation, %epoch
  %lastp = getelementptr %Usage, ptr %slot, i32 0, i32 1
  %prior = load ptr, ptr %lastp
  %last = select i1 %same, ptr %prior, ptr null
  %prefixp = getelementptr %Usage, ptr %slot, i32 0, i32 2
  %prefix = load i64, ptr %prefixp
  %base = select i1 %same, i64 %prefix, i64 0
  %inline = getelementptr %RegionHeader, ptr %header, i64 1
  %cursor = load ptr, ptr %header
  br label %loop
loop:
  %block = phi ptr [ %head, %entry ], [ %older, %advance ]
  %limit = phi ptr [ %cursor, %entry ], [ %saved, %advance ]
  %total = phi i64 [ %base, %entry ], [ %sum, %advance ]
  %first = icmp eq ptr %block, null
  %data = getelementptr %RegionBlock, ptr %block, i64 1
  %start = select i1 %first, ptr %inline, ptr %data
  %a = ptrtoint ptr %start to i64
  %b = ptrtoint ptr %limit to i64
  %length = sub i64 %b, %a
  %sum = add i64 %total, %length
  %reached = icmp eq ptr %block, %last
  br i1 %reached, label %done, label %advance
advance:
  %older = load ptr, ptr %block
  %savedp = getelementptr %RegionBlock, ptr %block, i32 0, i32 1
  %saved = load ptr, ptr %savedp
  br label %loop
done:
  %changed = icmp ne ptr %last, %head
  br i1 %changed, label %update, label %return
update:
  %head_data = getelementptr %RegionBlock, ptr %head, i64 1
  %begin = ptrtoint ptr %head_data to i64
  %end = ptrtoint ptr %cursor to i64
  %current = sub i64 %end, %begin
  %before = sub i64 %sum, %current
  store i64 %generation, ptr %slot
  store ptr %head, ptr %lastp
  store i64 %before, ptr %prefixp
  br label %return
return:
  ret i64 %sum
}

; Labels point into the program's read-only string table. Remember the
; first named allocation observed in each slot generation, across calls.
%Snapshot = type { ptr, i64, i64, ptr, i64 }
%Survey = type { i64, i64, [0 x %Snapshot] }
@unknown = private constant [2 x i8] c"-\00"
@root_path = private constant [1 x i8] zeroinitializer
@growth = private constant [43 x i8] c"growth %u %u %llu %llu %llu %llu\09%s\09%s\09%s\0A\00"
declare i32 @ProfileProcess()
declare i64 @ProfileMicros()
declare i32 @snprintf(ptr, i64, ptr, ...)
declare i32 @trace_stderr(ptr, i32)

define void @NameRegion(ptr %object, ptr %name) {
entry:
  %handle = call ptr @RegionOf(ptr %object)
  %absent = icmp eq ptr %handle, null
  br i1 %absent, label %done, label %check
check:
  %id = call i32 @RegionId(ptr %handle)
  %epoch = call i64 @RegionGeneration(ptr %handle)
  %record = call ptr @history(i32 %id)
  %slot = getelementptr %History, ptr %record, i32 0, i32 1
  %prior = load i64, ptr %slot
  %address = getelementptr %Owner, ptr %slot, i32 0, i32 1
  %label = load ptr, ptr %address
  %empty = icmp eq ptr %label, null
  %changed = icmp ne i64 %epoch, %prior
  %bind = or i1 %empty, %changed
  br i1 %bind, label %save, label %done
save:
  store i64 %epoch, ptr %slot
  store ptr %name, ptr %address
  br label %done
done:
  ret void
}

define void @BeginGrowth(ptr %object, ptr %survey) {
entry:
  store %Survey zeroinitializer, ptr %survey
  %handle = call ptr @RegionOf(ptr %object)
  call void @WatchRegion(ptr %survey, ptr %handle, ptr @root_path)
  ret void
}

; The root and many fields often share a single region. Collect distinct
; handles at loop entry, retaining the first path to each one.
define internal void @WatchRegion(ptr %survey, ptr %handle, ptr %path) {
entry:
  %absent = icmp eq ptr %handle, null
  %size = load i64, ptr %survey
  br i1 %absent, label %done, label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %next, %compare ]
  %state = getelementptr %Survey, ptr %survey, i32 0, i32 2, i64 %i
  %new = icmp eq i64 %i, %size
  br i1 %new, label %check, label %compare
compare:
  %known = load ptr, ptr %state
  %equal = icmp eq ptr %known, %handle
  %next = add i64 %i, 1
  br i1 %equal, label %done, label %loop
check:
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %flag = getelementptr %RegionHeader, ptr %header, i32 0, i32 2
  %moving = load i32, ptr %flag
  %ordinary = icmp eq i32 %moving, 0
  br i1 %ordinary, label %start, label %done
start:
  %generation = call i64 @RegionGeneration(ptr %handle)
  %before = call i64 @RegionUsage(ptr %header)
  %epoch = getelementptr %Snapshot, ptr %state, i32 0, i32 1
  %used = getelementptr %Snapshot, ptr %state, i32 0, i32 2
  %name = getelementptr %Snapshot, ptr %state, i32 0, i32 3
  %final = getelementptr %Snapshot, ptr %state, i32 0, i32 4
  store ptr %handle, ptr %state
  store i64 %generation, ptr %epoch
  store i64 %before, ptr %used
  store ptr %path, ptr %name
  store i64 %before, ptr %final
  %length = add i64 %size, 1
  store i64 %length, ptr %survey
  br label %done
done:
  ret void
}

define void @CountVisit(ptr %survey) {
entry:
  %slot = getelementptr %Survey, ptr %survey, i32 0, i32 1
  %count = load i64, ptr %slot
  %next = add i64 %count, 1
  store i64 %next, ptr %slot
  %size = load i64, ptr %survey
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %j, %advance ]
  %end = icmp eq i64 %i, %size
  br i1 %end, label %done, label %visit
visit:
  %state = getelementptr %Survey, ptr %survey, i32 0, i32 2, i64 %i
  %handle = load ptr, ptr %state
  %epoch = getelementptr %Snapshot, ptr %state, i32 0, i32 1
  %saved = load i64, ptr %epoch
  %generation = call i64 @RegionGeneration(ptr %handle)
  %same = icmp eq i64 %generation, %saved
  br i1 %same, label %sample, label %advance
sample:
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %after = call i64 @RegionUsage(ptr %header)
  %final = getelementptr %Snapshot, ptr %state, i32 0, i32 4
  store i64 %after, ptr %final
  br label %advance
advance:
  %j = add i64 %i, 1
  br label %loop
done:
  ret void
}

define void @EndGrowth(ptr %survey, ptr %label) {
entry:
  %size = load i64, ptr %survey
  %visits = getelementptr %Survey, ptr %survey, i32 0, i32 1
  %count = load i64, ptr %visits
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %j, %advance ]
  %end = icmp eq i64 %i, %size
  br i1 %end, label %done, label %advance
advance:
  %state = getelementptr %Survey, ptr %survey, i32 0, i32 2, i64 %i
  call void @ReportGrowth(ptr %state, ptr %label, i64 %count)
  %j = add i64 %i, 1
  br label %loop
done:
  ret void
}

define internal void @ReportGrowth(ptr %state, ptr %label, i64 %count) {
entry:
  %handle = load ptr, ptr %state
  %epoch = getelementptr %Snapshot, ptr %state, i32 0, i32 1
  %saved = load i64, ptr %epoch
  %generation = call i64 @RegionGeneration(ptr %handle)
  %same = icmp eq i64 %generation, %saved
  br i1 %same, label %measure, label %done
measure:
  %used = getelementptr %Snapshot, ptr %state, i32 0, i32 2
  %before = load i64, ptr %used
  %final = getelementptr %Snapshot, ptr %state, i32 0, i32 4
  %after = load i64, ptr %final
  %grew = icmp ugt i64 %after, %before
  br i1 %grew, label %report, label %done
report:
  %field = getelementptr %Snapshot, ptr %state, i32 0, i32 3
  %path = load ptr, ptr %field
  %pid = call i32 @ProfileProcess()
  %id = call i32 @RegionId(ptr %handle)
  %record = call ptr @history(i32 %id)
  %owner = getelementptr %History, ptr %record, i32 0, i32 1
  %first = load i64, ptr %owner
  %slot = getelementptr %Owner, ptr %owner, i32 0, i32 1
  %name = load ptr, ptr %slot
  %found = icmp ne ptr %name, null
  %valid = icmp eq i64 %first, %generation
  %known = and i1 %valid, %found
  %origin = select i1 %known, ptr %name, ptr @unknown
  %buffer = alloca [2048 x i8], align 16
  %n = call i32 (ptr, i64, ptr, ...) @snprintf(ptr %buffer, i64 2048, ptr @growth,
       i32 %pid, i32 %id, i64 %generation, i64 %before, i64 %after, i64 %count, ptr %label, ptr %origin, ptr %path)
  %fits = icmp ult i32 %n, 2048
  br i1 %fits, label %write, label %done
write:
  call i32 @trace_stderr(ptr %buffer, i32 %n)
  br label %done
done:
  ret void
}

; Use the same projection ABI as ordinary calls. Each eligible field has
; a distinct cell and a zero-terminated label in the same order.
define void @WatchFields(ptr %value, ptr %survey, ptr %plan, ptr %owners, ptr %labels, i32 %size) {
entry:
  %count = zext i32 %size to i64
  %cells = alloca { ptr, ptr }, i64 %count, align 8
  %table = alloca ptr, i64 %count, align 8
  call void @InitProjection(ptr %table, ptr %cells, ptr null, i64 %count)
  call void @ProjectFields(ptr %value, ptr %table, ptr %plan, ptr %owners)
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %next, %watch ]
  %label = phi ptr [ %labels, %entry ], [ %following, %watch ]
  %finished = icmp eq i64 %i, %count
  br i1 %finished, label %done, label %watch
watch:
  %cell = getelementptr { ptr, ptr }, ptr %cells, i64 %i
  %handle = load ptr, ptr %cell
  call void @WatchRegion(ptr %survey, ptr %handle, ptr %label)
  %length = call i64 @strlen(ptr %label)
  %width = add i64 %length, 1
  %following = getelementptr i8, ptr %label, i64 %width
  %next = add i64 %i, 1
  br label %loop
done:
  ret void
}

; Profile the occupied bytes in each movable segment. The newest cursor
; lives in Space until another segment is opened. Exclude spare capacity.
define internal i64 @occupied(ptr %space) {
entry:
  %head = load ptr, ptr %space
  %cursor = getelementptr %Space, ptr %space, i32 0, i32 1
  %end = load ptr, ptr %cursor
  br label %loop
loop:
  %block = phi ptr [ %head, %entry ], [ %older, %next ]
  %limit = phi ptr [ %end, %entry ], [ %saved, %next ]
  %total = phi i64 [ 0, %entry ], [ %sum, %next ]
  %data = getelementptr %Segment, ptr %block, i32 1
  %a = ptrtoint ptr %data to i64
  %b = ptrtoint ptr %limit to i64
  %used = sub i64 %b, %a
  %sum = add i64 %total, %used
  %older = load ptr, ptr %block
  %done = icmp eq ptr %older, null
  br i1 %done, label %exit, label %next
next:
  %slot = getelementptr %Segment, ptr %older, i32 0, i32 1
  %saved = load ptr, ptr %slot
  br label %loop
exit:
  ret i64 %sum
}

declare ptr @getenv(ptr)
declare i32 @strcmp(ptr, ptr)
declare i32 @atoi(ptr)
@selection = private constant [14 x i8] c"PTALK_MEASURE\00"
@period = private constant [12 x i8] c"PTALK_EVERY\00"
@record = private constant [35 x i8] c"compact %u %u %llu %lld %lld %lld\0A\00"

; Visits count separately for each live region, including reused slots.

define internal i1 @due(ptr %handle) {
entry:
  %setting = call ptr @getenv(ptr @period)
  %default = icmp eq ptr %setting, null
  br i1 %default, label %always, label %read
always:
  ret i1 true
read:
  %n = call i32 @atoi(ptr %setting)
  %off = icmp sle i32 %n, 0
  br i1 %off, label %observe, label %count
observe:
  ret i1 false
count:
  %id = call i32 @RegionId(ptr %handle)
  %epoch = call i64 @RegionGeneration(ptr %handle)
  %record = call ptr @history(i32 %id)
  %slot = getelementptr %History, ptr %record, i32 0, i32 2
  %saved = load i64, ptr %slot
  %same = icmp eq i64 %saved, %epoch
  %counter = getelementptr %Visits, ptr %slot, i32 0, i32 1
  %last = load i64, ptr %counter
  %prior = select i1 %same, i64 %last, i64 0
  %next = add i64 %prior, 1
  store i64 %epoch, ptr %slot
  store i64 %next, ptr %counter
  %interval = zext i32 %n to i64
  %remainder = urem i64 %next, %interval
  %copy = icmp eq i64 %remainder, 0
  ret i1 %copy
}

; A negative result distinguishes observation (-1) from a skipped move (-2).
define void @MeasureCompact(ptr %handle, ptr %roots, i32 %count, i32 %local_holds, ptr %site) {
entry:
  %key = call ptr @getenv(ptr @selection)
  %plain = icmp eq ptr %key, null
  br i1 %plain, label %ordinary, label %select
select:
  %which = call i32 @strcmp(ptr %key, ptr %site)
  %selected = icmp eq i32 %which, 0
  br i1 %selected, label %profile, label %ordinary
ordinary:
  call void @CompactRegion(ptr %handle, ptr %roots, i32 %count, i32 %local_holds)
  ret void
profile:
  %space = call ptr @MovableSpace(ptr %handle, i32 %local_holds)
  %pinned = icmp eq ptr %space, null
  br i1 %pinned, label %report, label %check
check:
  %head = load ptr, ptr %space
  %empty = icmp eq ptr %head, null
  br i1 %empty, label %report, label %measure
measure:
  %before = call i64 @occupied(ptr %space)
  %copy = call i1 @due(ptr %handle)
  br i1 %copy, label %trial, label %report
trial:
  %start = call i64 @ProfileMicros()
  call void @CompactRegion(ptr %handle, ptr %roots, i32 %count, i32 %local_holds)
  %end = call i64 @ProfileMicros()
  %elapsed = call i64 @llvm.usub.sat.i64(i64 %end, i64 %start)
  %next = load ptr, ptr %space
  %skipped = icmp eq ptr %head, %next
  %used = call i64 @occupied(ptr %space)
  %after = select i1 %skipped, i64 -2, i64 %used
  br label %report
report:
  %size = phi i64 [ -1, %profile ], [ 0, %check ], [ %before, %measure ], [ %before, %trial ]
  %kept = phi i64 [ -2, %profile ], [ 0, %check ], [ -1, %measure ], [ %after, %trial ]
  %us = phi i64 [ 0, %profile ], [ 0, %check ], [ 0, %measure ], [ %elapsed, %trial ]
  %pid = call i32 @ProfileProcess()
  %id = call i32 @RegionId(ptr %handle)
  %generation = call i64 @RegionGeneration(ptr %handle)
  %line = alloca [160 x i8], align 16
  %n = call i32 (ptr, i64, ptr, ...) @snprintf(ptr %line, i64 160, ptr @record, i32 %pid, i32 %id, i64 %generation, i64 %size, i64 %kept, i64 %us)
  call i32 @trace_stderr(ptr %line, i32 %n)
  ret void
}
