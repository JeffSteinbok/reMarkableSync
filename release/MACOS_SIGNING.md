# macOS signing and notarization

The **Create Release** workflow (`.github/workflows/release.yml`) signs the
native app with a Developer ID Application certificate and the hardened
runtime. It notarizes the app with an App Store Connect API key, staples the
ticket, and builds the DMG from the stapled app. It then signs, notarizes and
staples the DMG and verifies both with `codesign`, `stapler` and `spctl`. The
work is done by `release/sign_macos.sh`.

Pull requests and the **Build Executables** workflow never see these secrets.
They keep building ad-hoc signed test images with `release/build_macos.sh`.

Stable releases require a signed build. If any secret below is missing,
`check-macos-credentials` fails before the workflow bumps the version or
pushes the release tag. The signing job validates and uses the credentials
after the tag is created.

The explicit [ZIP prerelease](RELEASE_CHECKLIST.md#github-only-zip-prerelease)
skips both protected jobs. It builds no app or DMG and uses no Apple credentials.
The portable macOS ZIP lacks Developer ID signing and notarization, so Gatekeeper
may block launch.

## One-time setup (repository owner)

### 1. Developer ID Application certificate

This needs a paid Apple Developer Program membership. Only the Account Holder
can create Developer ID certificates.

1. On a Mac, open **Keychain Access**. Choose **Certificate Assistant >
   Request a Certificate From a Certificate Authority**. Save the request to
   disk.
2. At <https://developer.apple.com/account/resources/certificates>, create a
   **Developer ID Application** certificate (G2 Sub-CA) from that request.
   Download it and double-click it to install it in your login keychain.
3. In Keychain Access > My Certificates, select **Developer ID Application:
   <name> (<Team ID>)** together with its private key. Export them as a
   `.p12` file protected with a strong password.
4. Encode it for the secret: `base64 -i DeveloperID.p12 | pbcopy`.

The `.p12` must contain exactly one Developer ID Application identity. The
script refuses to sign if it finds none or several.

A **Developer ID Installer** certificate is not needed. The release ships a
DMG, not a `.pkg`, and DMGs are signed with the Application certificate.

### 2. App Store Connect API key for notarization

1. At <https://appstoreconnect.apple.com/access/integrations/api>, open
   **Team Keys** and generate a key with the **Developer** role.
2. Download `AuthKey_<KEYID>.p8`. Apple lets you download it only once.
3. Note the **Key ID** and the **Issuer ID** shown at the top of the page.
4. Encode the key: `base64 -i AuthKey_<KEYID>.p8 | pbcopy`.

### 3. GitHub environment and secrets

1. Go to **Settings > Environments** and create an environment named
   `macos-release`. Under **Deployment branches and tags**, choose
   **Selected branches and tags** and add only `main`. If you configure
   required reviewers, the credential check and signing job both use this
   environment.
2. Add these **environment secrets** to `macos-release`. Do not add them as
   repository secrets.

| Secret | Value |
| --- | --- |
| `MACOS_CERTIFICATE_P12_BASE64` | Base64 of the exported Developer ID Application `.p12` |
| `MACOS_CERTIFICATE_PASSWORD` | Password used when exporting the `.p12` |
| `MACOS_NOTARY_KEY_P8_BASE64` | Base64 of `AuthKey_<KEYID>.p8` |
| `MACOS_NOTARY_KEY_ID` | The API key's Key ID (10 characters) |
| `MACOS_NOTARY_ISSUER_ID` | The team's Issuer ID (a UUID) |

Delete the local `.p12`, `.p8` and their base64 copies after adding the
secrets. Keep a backup only somewhere encrypted.

## How the secrets are protected

- Only `check-macos-credentials` and `build-macos` in `release.yml`
  reference them. Both jobs require manual dispatch from `main` and use
  the `macos-release` environment.
- Both jobs have read-only repository permissions and use checkout without
  persisting the GitHub token. The signing job checks out the versioned tag
  and verifies it resolves to the commit SHA reported by the version bump job.
- The certificate is imported into a temporary keychain with a random
  password. The decoded `.p12` and `.p8` live in a private temporary
  directory. Both are deleted when the script exits, even after a failure.
  Variables holding secrets are unset once they have been used, and the
  script never enables shell tracing.

## What the script signs

PyInstaller puts the Python runtime, extension modules (`.so`) and dylibs in
`RemarkableSync.app/Contents/Frameworks` and links them into `Resources`. The
script walks the bundle depth-first, skipping symlinks. It signs every Mach-O
file and every nested `.framework`, `.app`, `.bundle` or `.xpc` before the
bundle that contains it. It signs the app last. Each signature uses a secure
timestamp and the hardened runtime (`--options runtime`), as notarization
requires. `codesign --deep` is used only to verify, never to sign.

## Entitlements

The app is signed with **no entitlements**. The hardened runtime blocks
writable-and-executable memory, unsigned libraries and debugger attachment.
Release CI checks the native tray path on the Developer ID-signed build.
The current signing configuration leaves these restrictions enabled:

- **JIT or unsigned executable memory**
  (`com.apple.security.cs.allow-jit`, `allow-unsigned-executable-memory`):
  the bundled CPython interpreter runs without a JIT. The installed-app
  smoke test in release CI exercises pystray's PyObjC callbacks with the
  hardened runtime enabled. The first successful signed run will confirm
  the current entitlement set for that path.
- **Library validation** (`com.apple.security.cs.disable-library-validation`):
  the app loads Apple system libraries and bundled dependencies. The bundled
  dependencies are all signed with the app's Team ID.
- **Network, Keychain, files and the menu bar**: SSH to the tablet, calls to AI
  providers, `keyring` access to the login keychain and the pystray status
  item need no entitlements outside the App Sandbox. The app is not sandboxed,
  because Developer ID distribution does not require it.

If a later dependency fails under the hardened runtime (for example, a crash
reporting a code-signing violation when a callback is created), add only the
specific entitlement it needs. Create `release/entitlements.plist`, pass it
with `--entitlements` when signing the app in `sign_macos.sh`, and record the
reason here.

## Verification

After stapling, the release workflow runs these checks:

- `codesign --verify --deep --strict` on the app, and `codesign --verify` on
  the DMG.
- `xcrun stapler validate` on the app and the DMG.
- `spctl --assess --type execute` on the app, and
  `spctl --assess --type open --context context:primary-signature` on the DMG.
  Every assessment must succeed and report `source=Notarized Developer ID`.
  A security-disabled override fails verification.
- The same `codesign`, `stapler` and `spctl` checks on the app inside the
  mounted, stapled DMG.
- A lifecycle smoke test on the final stapled DMG. CI copies the app to a
  temporary Applications directory, exercises same-version bundle replacement,
  checks the bundle version, launches the installed menu-bar app, triggers a
  native menu refresh, and removes the bundle. The test fails if the app exits
  or falls back to watch mode without a status icon.

A failure in any step fails the job and stops `create-release` from creating
the draft release. If notarization rejects an artifact,
the job log includes Apple's notarization log listing each rejected file.

The verified DMG and its SHA-256 sidecar are uploaded with the macOS portable
ZIP in the `macos-release-assets` artifact. The release job verifies the hashes
before attaching the files to the GitHub Release draft. The portable
`reMarkableSync-macOS.zip` CLI package is unsigned.

### Manual check on a clean Mac

Before the first signed release, download the DMG artifact on a Mac that has
never trusted the build, then run:

```bash
spctl --assess --type open --context context:primary-signature -v reMarkableSync-macOS.dmg
xcrun stapler validate reMarkableSync-macOS.dmg
```

Open the DMG, drag the app to Applications and launch it. It should open with
no Gatekeeper warning beyond the standard "downloaded from the Internet"
prompt. To exercise the menu bar app under the hardened runtime, use the
installed copy:

```bash
python release/smoke_macos_app.py /Applications/RemarkableSync.app/Contents/MacOS/RemarkableSync
```
