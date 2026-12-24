param(
    [string] $OpenSSL = $env:OPENSSL_ROOT_DIR,
    [switch] $Release
)
$ErrorActionPreference = "Stop"
Push-Location (Resolve-Path "$PSScriptRoot/../..")
try {
    if (!$OpenSSL) {
        $dll = Get-Command libssl-3-x64.dll -CommandType Application -ErrorAction SilentlyContinue
        if (!$dll) { throw "Supply -OpenSSL with the root of an OpenSSL 3 installation." }
        $OpenSSL = Split-Path $dll.Source
    }
    $root = (Resolve-Path $OpenSSL).Path
    $names = @("libssl.lib", "ssl-dynamic.lib")
    $dirs = @($root, "$root/lib", "$root/lib/VC/x64/MD")
    if ((Split-Path $root -Leaf) -eq 'bin') { $dirs += "$(Split-Path $root)/lib" }
    $libraries = foreach ($dir in $dirs) {
        foreach ($name in $names) {
            $crypto = $name.Replace("ssl", "crypto")
            if ((Test-Path "$dir/$name") -and (Test-Path "$dir/$crypto")) {
                "$dir/$name"
                "$dir/$crypto"
            }
        }
    }
    if (!$libraries) { throw "OpenSSL 3 import libraries were not found under $root." }
    $flags = @("--debug")
    if ($Release) { $flags = @() }
    $lib = $libraries[0..1]
    $source = 'examples/relay/main.mini'
    & executables/paultalk.exe compile $source @flags --build-dir temp_build -o temp_bin/relay.exe '--' @lib
    if ($LASTEXITCODE) { throw "Relay build failed." }
}
finally { Pop-Location }
