# Build an optional per-user MSI from the exact files staged for the ZIP.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Kit,
    [string]$Wix
)
$ErrorActionPreference = 'Stop'
$Kit = (Resolve-Path -LiteralPath $Kit).Path
$output = Split-Path -Parent $Kit
$stage = Join-Path $output 'installer'
New-Item -ItemType Directory -Path $stage -Force | Out-Null
if (!$Wix) {
    $archive = Join-Path $stage 'wix314-binaries.zip'
    $uri = 'https://github.com/wixtoolset/wix3/releases/download/wix3141rtm/wix314-binaries.zip'
    $digest = '6AC824E1642D6F7277D0ED7EA09411A508F6116BA6FAE0AA5F2C7DAA2FF43D31'
    if (!(Test-Path -LiteralPath $archive)) { Invoke-WebRequest -Uri $uri -OutFile $archive }
    if ((Get-FileHash -LiteralPath $archive).Hash -ne $digest) { throw 'WiX checksum mismatch' }
    $Wix = Join-Path $stage 'wix'
    [IO.Compression.ZipFile]::ExtractToDirectory($archive, $Wix, $true)
}
$label = & "$Kit\bin\ptalk.exe" --version
if ($LASTEXITCODE -or $label -notmatch '^PaulTalk (\d+\.\d+\.\d+)$') { throw "Bad version $label" }
$version = $Matches[1]

# One component per directory, with a per-user registry key as the key path.
# Keep directory identities stable as new files are added in future releases.
function Get-ComponentId([string]$relative) {
    $bytes = [Text.Encoding]::UTF8.GetBytes($relative)
    $hash = [Security.Cryptography.SHA256]::HashData($bytes)
    return 'D' + [Convert]::ToHexString($hash, 0, 16)
}

function Write-Directory([string]$path, [string]$id) {
    $relative = [IO.Path]::GetRelativePath($Kit, $path)
    $component = "Files_$id"
    $components.Add($component)
    $name = [Security.SecurityElement]::Escape($relative)
    $guid = [Guid]::ParseExact((Get-ComponentId "PaulTalk\$relative").Substring(1), 'N')
    $xml.WriteLine("<Component Id='$component' Guid='$guid' Win64='yes'>")
    $xml.WriteLine("<RegistryValue Root='HKCU' Key='Software\PaulTalk\Folders' Name='$name' Type='integer' Value='1' KeyPath='yes' />")
    $xml.WriteLine("<RemoveFolder Id='Clean_$id' On='uninstall' />")
    foreach ($file in Get-ChildItem -LiteralPath $path -File -Force | Sort-Object Name) {
        $source = [IO.Path]::GetRelativePath($Kit, $file.FullName)
        $key = Get-ComponentId $source
        $source = [Security.SecurityElement]::Escape($source)
        $xml.WriteLine("<File Id='F$key' Source='`$(var.Kit)\$source' />")
    }
    $xml.WriteLine('</Component>')
    foreach ($dir in Get-ChildItem -LiteralPath $path -Directory | Sort-Object Name) {
        $child = Get-ComponentId ([IO.Path]::GetRelativePath($Kit, $dir.FullName))
        $name = [Security.SecurityElement]::Escape($dir.Name)
        $xml.WriteLine("<Directory Id='$child' Name='$name'>")
        Write-Directory $dir.FullName $child
        $xml.WriteLine('</Directory>')
    }
}

$components = [Collections.Generic.List[string]]::new()
$manifest = Join-Path $stage 'files.wxs'
$xml = [IO.StreamWriter]::new($manifest)
try {
    $xml.WriteLine("<Wix xmlns='http://schemas.microsoft.com/wix/2006/wi'><Fragment>")
    $xml.WriteLine("<DirectoryRef Id='INSTALLDIR'>")
    Write-Directory $Kit 'INSTALLDIR'
    $xml.WriteLine("</DirectoryRef><ComponentGroup Id='SDK'>")
    foreach ($id in $components) { $xml.WriteLine("<ComponentRef Id='$id' />") }
    $xml.WriteLine('</ComponentGroup></Fragment></Wix>')
} finally {
    $xml.Dispose()
}
& "$Wix\candle.exe" -nologo -arch x64 "-dVersion=$version" "-dKit=$Kit" -out "$stage\\" "$PSScriptRoot\installer.wxs" $manifest
if ($LASTEXITCODE) { throw 'WiX compilation failed' }
# ICE91 warns about per-machine installs. This product is exclusively per-user.
& "$Wix\light.exe" -nologo -sice:ICE91 -out "$Kit.msi" "$stage\installer.wixobj" "$stage\files.wixobj"
if ($LASTEXITCODE) { throw 'WiX linking failed' }
$hash = (Get-FileHash -LiteralPath "$Kit.msi").Hash.ToLowerInvariant()
"$hash  $(Split-Path -Leaf $Kit).msi" | Set-Content -Encoding ascii -LiteralPath "$Kit.msi.sha256"
