# Run from the PaulTalk repository root with the same LLVM SDK as the compiler.
param([string]$Output = "artifacts/addresses")
$ErrorActionPreference = "Stop"
$lib = llvm-config --libdir
if ($LASTEXITCODE -ne 0) { throw "Cannot find the LLVM libraries." }
New-Item -ItemType Directory -Force -Path $Output | Out-Null
$libs = Get-ChildItem -Path $lib -Filter 'LLVM*.lib' | ForEach-Object { '"' + $_.FullName + '"' }
$libs += "psapi.lib shell32.lib advapi32.lib ole32.lib bcrypt.lib version.lib uuid.lib oldnames.lib ntdll.lib"
$libs | Set-Content -Encoding ascii -Path "$Output/llvm.rsp"
$oldRoots = $env:PTALK_PATH
$oldSource = $env:COMPILER_SRC
try {
    $env:PTALK_PATH = "COMPILER_SRC"
    $env:COMPILER_SRC = $PSScriptRoot
    $compiler = "executables/paultalk.exe"
    $argsForBuild = @("compile", "$PSScriptRoot/main.mini", "--debug", "--build-dir", "$Output/tools",
        "-o", "$Output/lower.exe", "--", "@$Output/llvm.rsp", "/debug:none,symtab", "/Brepro")
    & $compiler @argsForBuild
    if ($LASTEXITCODE -ne 0) { throw "Could not build the prototype." }
} finally {
    $env:PTALK_PATH = $oldRoots
    $env:COMPILER_SRC = $oldSource
}
