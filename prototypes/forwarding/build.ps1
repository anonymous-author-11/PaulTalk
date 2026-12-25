# Build the integrated compiler with private tables and cached objects.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot/../..").Path
$work = 'artifacts/forwarding'
$variables = 'PATH', 'PTALK_PATH', 'COMPILER_SRC', 'FRONTEND_TABLES'
$saved = @{}
foreach ($key in $variables) { $saved[$key] = [Environment]::GetEnvironmentVariable($key) }

function Build-Program($file, $output, $libraries = @()) {
    $options = @('compile', $file, '--debug', '--build-dir', "$work/hostcache", '-o', $output)
    if ($libraries.Count) { $options += @('--') + $libraries }
    & executables/ptalk.exe @options
    if ($LASTEXITCODE) { throw "Failed to compile $file" }
}

Push-Location $root
try {
    $env:PATH = "$root/executables;$env:PATH"
    $env:PTALK_PATH = $null
    $tables = "$work/tables"
    [void][IO.Directory]::CreateDirectory("$root/$tables")
    Build-Program 'lib/exhibits/parser_gen.ptalk' "$work/parser_gen.exe"
    & "$work/parser_gen.exe" lib/lr/paultalk.grammar lib/lr/paultalk.messages "$tables/scalar_tables.ptalk"
    if ($LASTEXITCODE) { throw 'Parser generation failed.' }

    $env:COMPILER_SRC = "$root/compiler"
    $env:FRONTEND_TABLES = "$root/$tables"
    $env:PTALK_PATH = 'COMPILER_SRC;FRONTEND_TABLES'
    $link = @('executables/ptalk_mlir.lib', 'bcrypt.lib', '/Brepro', '/debug:none,symtab')
    Build-Program 'compiler/main.ptalk' "$work/ptalk.exe" $link
    Write-Host "Built $work/ptalk.exe"
} finally {
    foreach ($key in $variables) { [Environment]::SetEnvironmentVariable($key, $saved[$key]) }
    Pop-Location
}
