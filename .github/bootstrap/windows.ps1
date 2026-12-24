# Verify a local seed, package it for CI, or provision a clean checkout.
[CmdletBinding(DefaultParameterSetName='Check')]
param(
    [Parameter(Mandatory, ParameterSetName='Pack')][string]$Pack,
    [Parameter(Mandatory, ParameterSetName='Install')][string]$Archive,
    [string]$Tools = 'executables'
)
$ErrorActionPreference = 'Stop'
$seed = Get-Content -Raw -LiteralPath "$PSScriptRoot/windows.json" | ConvertFrom-Json -AsHashtable

function Test-Seed([string]$Directory) {
    foreach ($name in $seed.Keys) {
        $file = Join-Path $Directory $name
        if (!(Test-Path -LiteralPath $file -PathType Leaf)) { return $false }
        if ((Get-FileHash -LiteralPath $file).Hash -ne $seed[$name]) { return $false }
    }
    return $true
}

if ($Archive) {
    # Only extract the five pinned files. Verify them before publishing any.
    $stage = New-Item -ItemType Directory -Path (Join-Path $Tools ([guid]::NewGuid()))
    $zip = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $Archive).Path)
    try {
        foreach ($name in $seed.Keys) {
            $entry = $zip.GetEntry($name)
            if (!$entry) { throw "Bootstrap archive is missing $name" }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $stage $name))
        }
        if (!(Test-Seed $stage)) { throw "Bootstrap archive does not match windows.json" }
        foreach ($name in $seed.Keys) {
            Move-Item -LiteralPath (Join-Path $stage $name) -Destination $Tools -Force
        }
    } finally {
        $zip.Dispose()
        foreach ($name in $seed.Keys) {
            $file = Join-Path $stage $name
            if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file }
        }
        Remove-Item -LiteralPath $stage.FullName
    }
}
if (!(Test-Seed $Tools)) {
    throw 'Missing or outdated bootstrap. Supply the pinned executables or configure PTALK_BOOTSTRAP_URL.'
}
if ($Pack) {
    $paths = $seed.Keys | ForEach-Object { Join-Path $Tools $_ }
    Compress-Archive -LiteralPath $paths -DestinationPath $Pack
}
Write-Output "Bootstrap verified. PaulTalk SHA256 $($seed['paultalk.exe'])"
