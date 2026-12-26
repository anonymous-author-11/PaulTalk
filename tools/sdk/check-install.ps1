# This test changes the current user's installation. Run on a disposable VM.
param(
    [Parameter(Mandatory)][string]$Installer,
    [Parameter(Mandatory)][string]$Work
)
$ErrorActionPreference = 'Stop'
$Installer = (Resolve-Path -LiteralPath $Installer).Path
$hash = (Get-Content -LiteralPath "$Installer.sha256" -First 1).Split(' ')[0]
if ((Get-FileHash -LiteralPath $Installer).Hash -ne $hash) { throw 'MSI checksum mismatch' }
$homeDir = Join-Path $env:LOCALAPPDATA 'PaulTalk'
if (Test-Path -LiteralPath $homeDir) { throw 'Expected a machine without PaulTalk' }
function Get-UserPath {
    # Preserve unexpanded references such as %LOCALAPPDATA% in the comparison.
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    if (!$key) { return '' }
    try {
        return [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    } finally {
        $key.Dispose()
    }
}

function Assert-UserPath([string]$expected, [string]$actual) {
    if ($actual.Equals($expected)) { return }
    $old = $expected.Split(';')
    $new = $actual.Split(';')
    $i = 0
    while ($i -lt $old.Count -and $i -lt $new.Count -and $old[$i] -ceq $new[$i]) { $i++ }
    throw "User PATH changed at entry $($i+1). Before: $($old.Count) entries. After: $($new.Count)."
}

$before = Get-UserPath
$client = (New-Item -ItemType Directory -Path $Work).FullName

function Invoke-Setup([string]$mode, [string]$log) {
    $argsList = @($mode, ('"{0}"' -f $Installer), '/qn', '/norestart', '/L*v', ('"{0}\{1}.log"' -f $client, $log))
    $job = Start-Process -FilePath "$env:SystemRoot\System32\msiexec.exe" -WindowStyle Hidden `
        -ArgumentList $argsList -Wait -PassThru
    if ($job.ExitCode) { throw "$log failed ($($job.ExitCode)). See $client\$log.log" }
}

Invoke-Setup '/i' 'install'
try {
    $entry = "$homeDir\bin"
    $prefix = $before
    if ($prefix -and !$prefix.EndsWith(';')) { $prefix += ';' }
    Assert-UserPath "$prefix$entry" (Get-UserPath)
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot;$homeDir\bin"
    foreach ($key in 'PTALK_HOME','PTALK_PATH','LIB','LIBPATH','INCLUDE','WindowsSdkDir','VCINSTALLDIR') {
        if (Test-Path "Env:$key") { Remove-Item -LiteralPath "Env:$key" }
    }
    Push-Location $client
    try {
        if ((Get-Command ptalk.exe).Source -ne "$homeDir\bin\ptalk.exe") { throw 'Wrong ptalk' }
        'import io; IO.print("installed");' | Set-Content -Encoding utf8 -LiteralPath 'hello.ptalk'
        $text = ptalk run hello.ptalk
        if ($LASTEXITCODE -or $text -cne 'installed') { throw 'First run failed' }
        ptalk compile hello.ptalk
        if ($LASTEXITCODE -or !(Test-Path -LiteralPath 'hello.exe')) { throw 'Compile failed' }
    } finally {
        Pop-Location
    }
} finally {
    Invoke-Setup '/x' 'uninstall'
}
if (Test-Path -LiteralPath "$homeDir\bin\ptalk.exe") { throw 'Compiler was left installed' }
$restored = Get-UserPath
if ($before.Equals("$restored;")) {
    Write-Output 'Uninstall removed one trailing semicolon. Every PATH entry is unchanged.'
} else {
    Assert-UserPath $before $restored
}
$text = & "$client\hello.exe"
if ($LASTEXITCODE -or $text -cne 'installed') { throw 'Program still depends on PaulTalk' }
