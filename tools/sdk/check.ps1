# Run in a new PowerShell process. All outputs stay in a fresh test directory.
param(
    [Parameter(Mandatory)][string]$Archive,
    [Parameter(Mandatory)][string]$Work,
    [switch]$Rebuild
)
$ErrorActionPreference = "Stop"
$Archive = (Resolve-Path -LiteralPath $Archive).Path
$expected = (Get-Content -LiteralPath "$Archive.sha256" -First 1).Split(' ')[0]
if ((Get-FileHash -LiteralPath $Archive).Hash -ne $expected) { throw "Archive checksum mismatch" }
if (Test-Path -LiteralPath $Work) { throw "Choose a new test directory" }

$root = (New-Item -ItemType Directory -Path $Work).FullName
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::ExtractToDirectory($Archive, $root)
$original = Join-Path $root ([IO.Path]::GetFileNameWithoutExtension($Archive))
$sdk = Join-Path $root "PaulTalk SDK"
$project = (New-Item -ItemType Directory -Path "$root\Example project").FullName
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
foreach ($key in "LIB", "LIBPATH", "INCLUDE", "PTALK_HOME", "PTALK_PATH", "OPENSSL_ROOT_DIR",
                 "WindowsSdkDir", "VCToolsInstallDir", "VCINSTALLDIR", "VSINSTALLDIR") {
    if (Test-Path -LiteralPath "Env:$key") { Remove-Item -LiteralPath "Env:$key" }
}

function Invoke-Program([string]$program, [string[]]$arguments) {
    $lines = & $program @arguments
    if ($LASTEXITCODE -ne 0) { throw "$program $arguments exited with $LASTEXITCODE" }
    return $lines
}

function Test-Hello([string]$program, [string[]]$arguments) {
    $result = @(Invoke-Program $program $arguments)
    if ($result.Count -ne 1 -or $result[0] -cne "hello world!") {
        throw "Unexpected output from $program ($result)"
    }
}

Set-Location -LiteralPath $project
$label = Invoke-Program "$original\bin\ptalk.exe" @("version")
if ($label -notmatch '^PaulTalk (\d+\.\d+\.\d+)$' -or
    (Split-Path -Leaf $original) -ne "paultalk-$($Matches[1])-windows-x86_64") {
    throw "The version reported by ptalk doesn't match the archive name ($label)"
}
Write-Output $label
Move-Item -LiteralPath $original -Destination $sdk
$compiler = "$sdk\bin\ptalk.exe"
$hello = "$sdk\examples\helloworld.ptalk"
foreach ($command in 'help', '--help', 'run --help', 'compile --help', 'profile --help') {
    Invoke-Program $compiler ($command.Split(' ')) | Out-Null
}
$source = Join-Path $project 'my program.ptalk'
[IO.File]::WriteAllText($source, [IO.File]::ReadAllText($hello), [Text.UTF8Encoding]::new($true))
Test-Hello $compiler @($source)
Invoke-Program $compiler @('compile', $source, '--debug', '--save-temps', 'inspect')
Test-Hello "$project\my program.exe" @()
# The linker inputs show whether moving the SDK forced a rebuild of the library.
$inputs = Get-Content -LiteralPath 'inspect/objects.rsp'
$installed = @($inputs | Where-Object { $_.Replace('\','/').Contains('/prebuilt/debug/') })
$local = @($inputs | Where-Object { !$_.Replace('\','/').Contains('/prebuilt/') })
if (!$installed.Count -or $local.Count -ne 1) {
    throw 'Only the application should need a new object for Hello World'
}
Write-Output "Relocated SDK used $($installed.Count) library inputs and one application object."
# The application's own declaration can be cached. All its library
# declarations should have come from the package, even after relocation.
$headers = @(Get-ChildItem -LiteralPath 'temp_build/headers' -Filter '*.interface' -File)
if ($headers.Count -gt 1) { throw 'Rebuilt declarations from the bundled library' }
if (Get-ChildItem -LiteralPath 'temp_build/tools' -File) {
    throw 'Fell back to hashing tools in the packaged compiler'
}

# A program using only the prelude needs a different subset of the helpers.
# Its first build should still only generate the program's own object.
$minimal = Join-Path $project 'minimal.ptalk'
[IO.File]::WriteAllText($minimal, 'print(42);')
$value = Invoke-Program $compiler @('run', $minimal, '--build-dir', 'minimal-cache')
if ($value -cne '42') { throw 'Unexpected output from the prelude alone' }
$objects = @(Get-ChildItem -LiteralPath 'minimal-cache/modules' -Recurse -File -Filter '*.o')
if ($objects.Count -ne 1) { throw 'Recompiled library code for a subset of its methods' }

# Compile in a fresh cache without optional accelerators. The original
# sources and individual objects must remain sufficient.
$rules = Join-Path $sdk 'runtime\compiled'
$lib = Join-Path $sdk 'prebuilt\debug'
$archives = @(Get-ChildItem -LiteralPath $lib -Filter '*.lib' -File)
if (!$archives.Count) { throw 'Missing debug libraries' }
$saved = New-Item -ItemType Directory -Path 'saved'
try {
    Move-Item -LiteralPath $rules -Destination $saved.FullName
    foreach ($member in $archives) {
        Move-Item -LiteralPath $member.FullName -Destination $saved.FullName
    }
    Test-Hello $compiler @('run', $source, '--build-dir', 'fallback')
} finally {
    $copy = Join-Path $saved.FullName 'compiled'
    if (Test-Path -LiteralPath $copy) { Move-Item -LiteralPath $copy -Destination $rules }
    foreach ($member in Get-ChildItem -LiteralPath $saved.FullName -Filter '*.lib') {
        Move-Item -LiteralPath $member.FullName -Destination $lib
    }
}
$long = Join-Path $project ('long folder ' + ('x' * 105))
New-Item -ItemType Directory -Path $long | Out-Null
Push-Location -LiteralPath $long
try {
    Test-Hello $compiler @('run', $source)
    Test-Hello $compiler @('run', $source, '--build-dir', 'my cache')
} finally {
    Pop-Location
}
Test-Hello $compiler @("run", $hello)
$profileOutput = @(Invoke-Program $compiler @("profile", $hello))
if ($profileOutput[0] -ne "hello world!" -or $profileOutput.Count -lt 2) {
    throw "Expected both the program output and a region report"
}
foreach ($mode in "debug", "release", "gc", "bump") {
    $output = "$project\$mode.exe"
    $options = @("compile", $hello, "-o", $output)
    if ($mode -ne "release") { $options += "--debug" }
    if ($mode -in "gc", "bump") { $options += @("--backend", $mode) }
    Invoke-Program $compiler $options
    Test-Hello $output @()
    if ($mode -eq 'release') {
        $key = Get-Content -LiteralPath "$sdk\prebuilt\release\key" -First 1
        $units = @(Get-ChildItem -LiteralPath "temp_build\modules\$key" -Filter '*.unit' -File)
        if ($units.Count -ne 1) { throw 'Expected only the release application to need compiling' }
    }
    Write-Output "$mode passed"
}
Invoke-Program $compiler @("run", "$sdk\intro.ptalk") | Out-Null
Invoke-Program $compiler @("compile", "$sdk\examples\relay\main.ptalk", "--debug", "-o", "relay.exe")
Invoke-Program "$project\relay.exe" @("--help") | Out-Null

# Editing a library method body must replace its prebuilt object without
# invalidating its callers. A syntax error alone cannot exercise that case.
$dependency = Join-Path $sdk 'lib\io\index.ptalk'
$previous = [IO.File]::ReadAllBytes($dependency)
try {
    $client = Join-Path $project 'bool.ptalk'
    [IO.File]::WriteAllText($client, 'import io; IO.print(true);')
    if ((Invoke-Program $compiler @('run', $client)) -cne 'true') { throw 'Bad initial output' }
    $changed = [IO.File]::ReadAllText($dependency).Replace('print("true")', 'print("edited")')
    [IO.File]::WriteAllText($dependency, $changed)
    if ((Invoke-Program $compiler @('run', $client)) -cne 'edited') { throw 'Used stale library code' }
    [IO.File]::AppendAllText($dependency, "`nclass Invalid { def broken( }`n")
    $failure = & $compiler run $source 2>&1
    if ($LASTEXITCODE -eq 0 -or "$failure" -notmatch 'error:') {
        throw 'Invalid library edit went undetected'
    }
} finally {
    [IO.File]::WriteAllBytes($dependency, $previous)
}
if ((Invoke-Program $compiler @('run', $client)) -cne 'true') { throw 'Restore ignored' }
Test-Hello $compiler @('run', $source)
if ($Rebuild) {
    Invoke-Program "$sdk\rebuild.cmd" @()
    $rebuilt = "$sdk\bin\rebuilt.exe"
    Test-Hello $rebuilt @("run", $hello)

    # Workers also invoke bin\ptalk.exe. Use the rebuilt compiler for
    # every step of the next generation in this disposable extraction.
    # Rename each finished executable. Windows can still have its image
    # mapped when the process exits, so don't open it for writing.
    $originalCompiler = "$sdk\bin\distributed.exe"
    Move-Item -LiteralPath $compiler -Destination $originalCompiler
    try {
        Move-Item -LiteralPath $rebuilt -Destination $compiler
        Invoke-Program "$sdk\rebuild.cmd" @()
        if ((Get-FileHash $rebuilt).Hash -ne (Get-FileHash $compiler).Hash) {
            throw "Successive compiler rebuilds differ"
        }
    } finally {
        if (Test-Path -LiteralPath $compiler) {
            Move-Item -LiteralPath $compiler -Destination "$sdk\bin\first.exe"
        }
        Move-Item -LiteralPath $originalCompiler -Destination $compiler
    }
}
Write-Output "SDK checks passed in $root"
