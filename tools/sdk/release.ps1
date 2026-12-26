# Build from a clean source revision. Publishing always requires a separate
# decision on GitHub, even when the maintainer requests a draft.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Llvm,
    [Parameter(Mandatory)][string]$Redist,
    [string]$Wix,
    [string]$Output,
    [switch]$Draft
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot/../..").Path
if (!$Output) { $Output = Join-Path $root "artifacts/sdk/$(Get-Date -Format 'yyyyMMdd-HHmmss')" }

function Invoke-Checked([string]$tool, [string[]]$arguments) {
    & $tool @arguments
    if ($LASTEXITCODE) { throw "$tool exited with status $LASTEXITCODE" }
}

function Get-ReleaseCommit {
    $changes = Invoke-Checked git @('status', '--porcelain', '--', '.github', 'compiler', 'tools', 'lib',
        'executables', 'data_files', 'standalone', 'examples/relay', 'intro.ptalk', 'README.md')
    if ($changes) { throw "Commit the release inputs before creating a GitHub draft." }
    $commit = Invoke-Checked git @('rev-parse', 'HEAD')
    $remote = Invoke-Checked git @('ls-remote', 'origin', 'refs/heads/main')
    if (!$remote -or $remote.Split()[0] -ne $commit) { throw "Push the reviewed commit to main first." }
    return $commit
}

Push-Location -LiteralPath $root
try {
    if ($Draft) {
        $commit = Get-ReleaseCommit
        & "$root/.github/bootstrap/windows.ps1"
        Invoke-Checked gh @('auth', 'status', '--active')
    }
    $out = [IO.Path]::GetFullPath($Output, $root)
    if (Test-Path -LiteralPath $out) { throw "Choose a fresh output directory" }
    Invoke-Checked cmake @("-Dllvm=$Llvm", "-Dredist=$Redist", "-Doutput=$out", '-P', 'tools/sdk/build.cmake')
    $archives = @(Get-ChildItem -LiteralPath $out -File -Filter 'paultalk-*-windows-x86_64.zip')
    if ($archives.Count -ne 1) { throw "Expected a single SDK ZIP" }
    $zip = $archives[0]
    if ($zip.BaseName -notmatch '^paultalk-(\d+\.\d+\.\d+)-windows-x86_64$') { throw 'Bad package name' }
    $version = $Matches[1]
    $kit = Join-Path $out $zip.BaseName
    & "$PSScriptRoot/installer.ps1" -Kit $kit -Wix $Wix
    Invoke-Checked pwsh @('-NoProfile', '-File', "$PSScriptRoot/check.ps1", '-Archive',
        $zip.FullName, '-Work', "$out/trial", '-Rebuild')
    $files = @("$kit.zip", "$kit.zip.sha256", "$kit.msi", "$kit.msi.sha256")
    $files | ForEach-Object { Write-Output $_ }
    if ($Draft) {
        if ((Get-ReleaseCommit) -ne $commit) { throw 'Source revision changed during packaging' }
        $note = @'
Both Windows x64 downloads include the PaulTalk compiler, standard library and linker.

* **MSI installer** — Install for your Windows account, open a new terminal and run `ptalk version`.
* **Portable ZIP** — Extract the entire archive. From the extracted folder, run `.\bin\ptalk.exe run examples\helloworld.ptalk`.

Save this program as `hello.ptalk`.

```text
import io;

IO.print("hello world!");
```

Run `ptalk run hello.ptalk` from the folder containing the file. To keep the executable, run `ptalk compile hello.ptalk`. With the portable ZIP, use the path to `bin\ptalk.exe` in place of `ptalk`.
'@
        Invoke-Checked gh (@('release', 'create', "v$version", '--draft',
            '--target', $commit, '--title', "PaulTalk $version", '--notes', $note) + $files)
    }
} finally {
    Pop-Location
}
