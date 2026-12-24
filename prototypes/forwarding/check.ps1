param([switch] $Release, [string] $Compiler = 'executables/paultalk.exe')

$ErrorActionPreference = 'Stop'
$examples = [ordered]@{
    dispatch   = '4 5 4 5'
    subtype    = 'Ada 7 100 Grace'
    adapter    = '7'
    surface    = 'Ada Grace 9 100 false false'
    chained    = 'Ada 14 5 99'
    bounds     = '4 7 2 7 2 9 5 6 8 2'
    indexing   = '1 2 5 3 3 10 1 1'
    storage    = '107 12 7 103 111'
    named      = 'Livia Livia'
    references = 'Ella Alex Pat'
    covariance = '0 7'
    generic    = '2 2 73 17'
    overloads  = '3 4'
    pixel      = '11 9 2'
    cursor     = 'one two three true'
    factory    = '-1 37 0'
    contract   = '0'
}
$rejected = [ordered]@{
    read          = "Forwarded field '@n' is private"
    write         = "Forwarded field '@n' is private"
    getter        = "Unknown field '@hidden'"
    variance      = "Forwarded field '@value' is private"
    setter        = 'Cannot set a forwarding target'
    rebind        = "Initialize forwarding target '@parent' once"
    repeated      = "Initialize forwarding target '@parent' once"
    uninitialized = "Uninitialized field '@parent'"
    constructor   = "'Child.init' expects 1 argument"
    factory       = "constructs Self using init()"
    wrong_factory = "constructs Self using init(@x : i32)"
    self_result   = "Implement 'copy' explicitly"
    regions       = "requires 'ret' and '@parent' to share a region"
    competing     = 'Two targets supply it'
    extra         = "Listing has no method 'salary'"
    cycle         = 'Cyclic forwarding'
    indexing      = "'Series[Unordered].lower_bound' requires Unordered <: Comparable[Unordered]"
    bound         = "'Ranked[i32].score' requires Marker <: Hashable"
    both          = "'Ranked[bool].both' requires bool <: Comparable[bool]"
    compound      = "'Keys[Marker].tag' requires Pair[Marker, i32] <: Hashable"
}

$oldPath = $env:PATH
Push-Location "$PSScriptRoot/../.."
try {
    $env:PATH = "$PWD/executables;$env:PATH"
    $work = 'artifacts/forwarding'
    [void][IO.Directory]::CreateDirectory("$PWD/$work")
    $image = (Resolve-Path -LiteralPath $Compiler).Path
    $options = @('--build-dir', "$work/cache")
    if (!$Release) { $options += '--debug' }
    foreach ($test in $examples.Keys) {
        $exe = "$work/$test.exe"
        & $image compile "$PSScriptRoot/examples/$test.mini" @options -o $exe
        if ($LASTEXITCODE) { throw "Could not compile $test" }
        $lines = & $exe
        if ($LASTEXITCODE) { throw "$test exited with $LASTEXITCODE" }
        $actual = ($lines | Where-Object { $_ }) -join ' '
        if ($actual -ne $examples[$test]) { throw "$test produced '$actual', expected '$($examples[$test])'" }
        Write-Host "Passed $test"
    }
    foreach ($test in $rejected.Keys) {
        $ErrorActionPreference = 'Continue'
        $message = & $image --emit-mlir "$PSScriptRoot/reject/$test.mini" NUL windows lib "$PSScriptRoot/examples" 2>&1
        $ErrorActionPreference = 'Stop'
        if ($LASTEXITCODE -ne 1 -or !($message -join ' ').Contains($rejected[$test])) {
            throw "Expected '$($rejected[$test])' for $test. Got '$message'"
        }
    }
    Write-Host "Passed $($examples.Count) programs and $($rejected.Count) rejection checks."
} finally {
    $env:PATH = $oldPath
    Pop-Location
}
