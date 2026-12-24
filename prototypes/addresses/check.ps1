param([string]$Output = "artifacts/addresses")
$ErrorActionPreference = "Stop"
& "$PSScriptRoot/build.ps1" -Output $Output
$source = "$PSScriptRoot/example.ll"
$modes = @("original", "inputs", "both", "split", "slots", "reuse", "direct", "views")
$passes = "always-inline,function(sroa,early-cse,simplifycfg,instcombine<max-iterations=2;no-verify-fixpoint>),globaldce"
$flags = @("-mtriple=x86_64-pc-windows-msvc", "-O0", "-filetype=obj", "--no-stack-slot-sharing",
    "--no-stack-coloring", "--join-liveintervals=false", "-exception-model=wineh",
    "--optimize-regalloc", "--enable-misched=false", "--fast-isel=false", "--regalloc=basic")

function CallerSize($ObjectFile) {
    $start = $null
    $symbols = llvm-nm -n $ObjectFile
    foreach ($symbol in $symbols) {
        if ($symbol -notmatch '^([a-fA-F0-9]+) T (\S+)') { continue }
        $address = [Convert]::ToInt64($Matches[1], 16)
        if ($null -ne $start) { return $address - $start }
        if ($Matches[2] -eq "three_calls") { $start = $address }
    }
    throw "Cannot locate three_calls in $ObjectFile."
}

foreach ($mode in $modes) {
    $unit = $source
    if ($mode -ne "original") {
        $unit = "$Output/$mode.bc"
        & "$Output/lower.exe" $mode $source $unit
        if ($LASTEXITCODE) { throw "Rewriting failed for $mode." }
        llvm-dis $unit -o "$Output/$mode.ll"
        if ($LASTEXITCODE) { throw "Reading the bitcode failed for $mode." }
    }
    opt "-passes=$passes" $unit -S -o "$Output/$mode.optimized.ll"
    if ($LASTEXITCODE) { throw "Optimizing failed for $mode." }
    llc @flags "$Output/$mode.optimized.ll" -o "$Output/$mode.obj"
    if ($LASTEXITCODE) { throw "Generating code failed for $mode." }
    & executables/lld.exe -flavor link /entry:main /subsystem:console "/out:$Output/$mode.exe" "$Output/$mode.obj" msvcrt.lib
    if ($LASTEXITCODE) { throw "Linking failed for $mode." }
    & "$Output/$mode.exe"
    if ($LASTEXITCODE) { throw "Wrong value in $mode." }
    $bytes = CallerSize "$Output/$mode.obj"
    Write-Output "$mode passed. three_calls occupies $bytes bytes including alignment."
}
