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
    $result = Invoke-Program $program $arguments
    if ($result -ne "hello world!") { throw "Unexpected output from $program ($result)" }
}

Set-Location -LiteralPath $project
Invoke-Program "$original\bin\ptalk.exe" @("version")
Move-Item -LiteralPath $original -Destination $sdk
$compiler = "$sdk\bin\ptalk.exe"
$hello = "$sdk\examples\helloworld.ptalk"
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
    Write-Output "$mode passed"
}
Invoke-Program $compiler @("run", "$sdk\intro.ptalk") | Out-Null
Invoke-Program $compiler @("compile", "$sdk\examples\relay\main.ptalk", "--debug", "-o", "relay.exe")
Invoke-Program "$project\relay.exe" @("--help") | Out-Null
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
