# Stable releases only. See WINDOWS_SIGNING.md for the protected environment.
[CmdletBinding(DefaultParameterSetName='Sign')]
param(
    [Parameter(Mandatory, ParameterSetName='Check')]
    [switch]$CheckCredentials,
    [Parameter(Mandatory, ParameterSetName='Sign')]
    [Parameter(Mandatory, ParameterSetName='Verify')]
    [string]$Path,
    [Parameter(Mandatory, ParameterSetName='Verify')]
    [switch]$VerifyOnly
)

$ErrorActionPreference = 'Stop'
if ($env:WINDOWS_SIGNER_SHA256 -notmatch '\A[0-9a-fA-F]{64}\z') {
    throw 'Expected WINDOWS_SIGNER_SHA256 to contain a SHA-256 certificate fingerprint'
}

if (!$VerifyOnly) {
    foreach ($name in 'AZURE_TENANT_ID', 'AZURE_CLIENT_ID', 'AZURE_CLIENT_SECRET') {
        if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name))) {
            throw "Missing Windows signing credential: $name"
        }
    }
    if ($env:WINDOWS_VAULT_NAME -notmatch '\A[a-z][a-z0-9-]{1,22}[a-z0-9]\z' -or
        $env:WINDOWS_CERTIFICATE_NAME -notmatch '\A[a-z0-9][a-z0-9-]{0,126}\z') {
        throw 'Missing or invalid Windows vault or certificate name'
    }
    if ($CheckCredentials) { return }

    # -kvm uses DefaultAzureCredential. Allow only the step's environment
    # credentials, never pass the client secret on the command line.
    $env:AZURE_TOKEN_CREDENTIALS = 'EnvironmentCredential'
    & "$env:RUNNER_TEMP\signing\AzureSignTool.exe" sign -q -kvm `
        -kvu "https://$env:WINDOWS_VAULT_NAME.vault.azure.net" -kvc $env:WINDOWS_CERTIFICATE_NAME `
        -fd sha256 -tr http://timestamp.digicert.com -td sha256 $Path
    if ($LASTEXITCODE -ne 0) { throw 'Windows signing or RFC 3161 timestamping failed' }
    Remove-Item Env:AZURE_CLIENT_SECRET
}

# Use the Windows SDK's Authenticode policy. /tw returns a warning for a
# missing timestamp, and both warnings and errors must stop the release.
$sdk = "${env:ProgramFiles(x86)}\Windows Kits\10\bin"
$tool = Get-ChildItem "$sdk\10.*\x64\signtool.exe" -File |
    Sort-Object { [version]$_.Directory.Parent.Name } -Descending |
    Select-Object -First 1
if (!$tool) { throw 'Windows SDK SignTool not found' }
& $tool.FullName verify /pa /all /tw $Path
if ($LASTEXITCODE -ne 0) { throw 'SignTool verification failed' }

$signature = Get-AuthenticodeSignature -LiteralPath $Path
if ($signature.Status -ne 'Valid' -or $signature.SignatureType -ne 'Authenticode' -or
    !$signature.SignerCertificate -or !$signature.TimeStamperCertificate) {
    throw 'Expected a valid timestamped Authenticode signature'
}
$algorithm = [System.Security.Cryptography.HashAlgorithmName]::SHA256
if ($signature.SignerCertificate.GetCertHashString($algorithm) -ne $env:WINDOWS_SIGNER_SHA256) {
    throw 'Unexpected Windows signing certificate'
}
