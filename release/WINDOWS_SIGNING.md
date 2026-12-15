# Windows release signing

Only stable **Create Release** runs dispatched from `main` use the protected
`windows-release` environment. PRs, **Build Executables**, local development
builds and GitHub-only ZIP prereleases stay unsigned. Use the
[development installer instructions](BUILD_EXECUTABLES.md) for local tests.

## Owner setup before the first stable release

1. Confirm the publisher identity, budget, certificate authority (CA) and
   incident contacts. Obtain a publicly trusted RSA code-signing certificate
   from a CA that supports issuance to an Azure Key Vault Premium HSM.
   Generate a non-exportable RSA-HSM key in the vault, submit the CSR per
   the CA's attestation requirements, and merge the issued certificate and
   chain into the pending request. Keep the private key in the HSM.
   Record the serial, expiration and SHA-256 fingerprint from the CA-approved
   public **leaf** certificate. For a DER-encoded `.cer`, use
   `(Get-FileHash publisher.cer -Algorithm SHA256).Hash`. A Windows SHA-1
   thumbprint or hash of a PEM text file will fail verification.
2. Create a dedicated Entra service principal with only certificate get and
   key get/sign access for this identity in a dedicated signing vault. Grant
   no secret read, export or management permissions. Enable audit logging.
   Allow the Windows runner to reach Entra, the public Azure vault endpoint,
   NuGet, CA chain/revocation services and the
   [DigiCert RFC 3161 service](https://knowledge.digicert.com/solution/troubleshooting-timestamping-problems).
3. In GitHub **Settings → Environments**, create `windows-release`, allow
   only the `main` branch (no tags), require trusted reviewers and prevent
   self-review. Protect changes to the workflow and release scripts. Check
   the source commit and workflow before approving each protected job.
   Add these **environment secrets** only. Never use repository-wide secrets,
   command-line passwords, debug tracing or logs to transfer credentials.

| Secret | Value |
| --- | --- |
| `WINDOWS_TENANT_ID` | Entra tenant ID |
| `WINDOWS_CLIENT_ID` | Signing application's client ID |
| `WINDOWS_CLIENT_SECRET` | Client secret value |
| `WINDOWS_VAULT_NAME` | Vault name without URL or domain |
| `WINDOWS_CERTIFICATE_NAME` | Key Vault certificate name, current version |
| `WINDOWS_SIGNER_SHA256` | Approved leaf fingerprint, 64 hex digits without separators |

## Release gates

The read-only credential preflight checks configuration before the version
bump. For the client secret it receives only a flag indicating whether the
value is nonempty. It makes no signing request. Whitespace-only credentials,
authentication, key access and trust failures can still consume a version
because signing happens after tagging.
Do not move a tag or publish partial outputs.

The Windows build verifies the checked-out tag against the bump job's commit.
It installs [AzureSignTool 8.0.0](https://www.nuget.org/packages/AzureSignTool/8.0.0)
with the runner's .NET SDK (10 or later). Only the two signing steps receive
the client secret. They run inline from the runner's temporary directory
with PowerShell profiles disabled and invoke the signer by absolute path.
Dependency installation, tool setup, packaging, verification and smoke
tests receive no client secret. The signer uses [environment credentials](https://learn.microsoft.com/en-us/dotnet/azure/sdk/authentication/credential-chains)
and requests SHA-256 file and RFC 3161 timestamp digests. It signs the
PyInstaller executable before packaging, then signs Setup after Inno Setup
compilation and ProductVersion normalization. The ZIP contains the same
signed executable as the installer.

**Residual risk.** Steps in the Windows build share one runner. A compromised
dependency or earlier build process could modify the signer, change the
runner environment, replace an artifact or observe a later signing process.
Review the toolchain and dependencies before approving the protected job.
For stronger isolation, consider fresh signing runners with a controlled
artifact handoff. During provisioning, evaluate GitHub OIDC federation with
Entra scoped to this repository and the protected `windows-release` environment
to replace the long-lived secret. That requires separate trust configuration,
workflow permission and signer authentication changes. This workflow uses
the client secret and grants no OIDC token permission to Windows jobs.

[Windows SDK SignTool](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool)
checks Authenticode policy and timestamps. Any error or warning stops the job.
PowerShell also requires a valid embedded signature, a timestamp certificate
and the approved signer fingerprint. CI checks the installed bytes, then
rechecks Setup and the executable extracted from the final ZIP before
generating SHA-256 sidecars. The release job checks the sidecars before
creating a stable draft. Publication still requires manual review.

On a clean Windows machine, check the draft sidecars against `Get-FileHash`,
extract the ZIP and run the following from a trusted checkout in PowerShell 7
with the Windows SDK. Substitute the reviewed public fingerprint, version and paths.

```powershell
$env:WINDOWS_SIGNER_SHA256 = '<approved leaf SHA-256>'
./release/sign_windows.ps1 -VerifyOnly -Path .\RemarkableSync-Setup-X.Y.Z.exe
./release/sign_windows.ps1 -VerifyOnly -Path .\reMarkableSync-Windows\reMarkableSync\RemarkableSync.exe
```

Confirm the expected publisher and test offline installation and upgrade
before publishing. SmartScreen can still warn about a new publisher or file.
Investigate unexpected warnings and never bypass a failed signature check.

## Rotation

Track both client-secret and certificate expiry. Before client-secret
expiry, create a replacement, update the environment secret, verify the next
authorized build and remove the old credential. For renewal, issue a new
key and certificate under a new name. Pause releases while switching the
name and independently verified fingerprint together. Review both signed
artifacts in a fresh draft before retiring the old signing access. Retain
public certificates, timestamps and audit records for old releases.

The CI fingerprint is independent of `_UPDATE_SIGNER_PINS["win32"]` in
`remarkablesync/update_installer.py`. Installer handoff stays disabled without
a reviewed application pin. Plan a separate reviewed pin change for each
renewal. Clients pinned to an old leaf need a manually verified upgrade
when the signer changes. Never disable identity checks to bridge rotation.

## Emergency revocation

1. Stop workflows and draft publication, disable the principal and key,
   revoke its access and remove affected environment credentials. Preserve
   workflow logs, vault audit records, certificate serials and asset hashes.
2. Contact the issuing CA immediately for emergency revocation of affected
   certificates. Establish the compromise window and identify all potentially
   affected versions, including timestamped artifacts.
3. Withdraw affected downloads, notify users and distributors of unsafe
   versions and hashes, and advise users to stop installation and updates.
   Investigate and remediate the source of compromise.
4. Rebuild from a reviewed clean commit using new credentials, key and
   certificate. Update pins, repeat all gates and publish recovery instructions
   for a manually verified clean upgrade before resuming releases.
