# Exercise the per-user installer without a tablet or a build-machine Python.
$ErrorActionPreference = 'Stop'
$version = $env:RELEASE_VERSION
$installer = (Resolve-Path "RemarkableSync-Setup-$version.exe").Path
$productVersion = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($installer).ProductVersion
if ($productVersion -cne $version) {
    throw "Installer ProductVersion '$productVersion' does not match '$version'"
}

$installDir = Join-Path $env:LOCALAPPDATA 'Programs\RemarkableSync'
$exe = Join-Path $installDir 'RemarkableSync.exe'
$expectedHash = (Get-FileHash 'dist\reMarkableSync\RemarkableSync.exe').Hash
$uninstaller = Join-Path $installDir 'unins000.exe'
if (Test-Path -LiteralPath $installDir) {
    throw "Expected a clean installation directory: $installDir"
}

function Invoke-Installer([string]$Path, [string]$LogName) {
    $log = Join-Path $env:RUNNER_TEMP "$LogName.log"
    $process = Start-Process -FilePath $Path -ArgumentList @(
        '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=`"$log`""
    ) -PassThru -Wait
    if ($process.ExitCode -ne 0) {
        if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log }
        throw "$LogName failed with exit code $($process.ExitCode)"
    }
}

function Assert-InstalledVersion([string]$Expected) {
    $output = & $exe --version
    if ($LASTEXITCODE -ne 0 -or ($output -join "`n") -notmatch "reMarkableSync v$([regex]::Escape($Expected))\s") {
        throw "Installed executable did not report version $Expected. Output: $output"
    }
}

Set-Location $env:RUNNER_TEMP
'PYTHONHOME', 'PYTHONPATH', 'TCL_LIBRARY', 'TK_LIBRARY' | ForEach-Object {
    Remove-Item "Env:$_" -ErrorAction SilentlyContinue
}
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"

if ($env:PREVIOUS_INSTALLER) {
    Invoke-Installer $env:PREVIOUS_INSTALLER 'remarkablesync-previous-install'
    Assert-InstalledVersion $env:PREVIOUS_VERSION
}
else {
    Write-Host 'No previous installer available. Exercising same-version reinstall.'
    Invoke-Installer $installer 'remarkablesync-first-install'
    Assert-InstalledVersion $version
}

Invoke-Installer $installer 'remarkablesync-upgrade'
if ((Get-FileHash $exe).Hash -ne $expectedHash) {
    throw 'Installed executable differs from the original build'
}
Assert-InstalledVersion $version
& $exe status-ui-smoke-test
if ($LASTEXITCODE -ne 0) { throw 'Installed status UI smoke test failed' }

Invoke-Installer $uninstaller 'remarkablesync-uninstall'
if (Test-Path -LiteralPath $installDir) {
    throw "Uninstall left the installation directory: $installDir"
}
