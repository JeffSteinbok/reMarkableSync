# Building Self-Contained Executables

This guide explains how to build self-contained executables for macOS and Windows that can be distributed to non-technical users.

**Note: This tool has been tested exclusively on reMarkable 2. Compatibility with reMarkable 1 is not guaranteed.**

For current package versions, use the [Homebrew tap](https://github.com/JeffSteinbok/homebrew-remarkablesync)
or the [GitHub Releases page](https://github.com/JeffSteinbok/reMarkableSync/releases/latest).
The in-repo Homebrew formula is a template whose URL and checksum the release
workflow replaces before updating the tap. The WinGet manifests in
`release/winget/` are a snapshot for v2.1.5.

## Official release downloads

By default, **Create Release** builds from the version tag, verifies the
installers and portable bundles, and attaches these files to the GitHub Release
draft. Each file has a same-named `.sha256` sidecar.

| Asset | Distribution |
| --- | --- |
| `RemarkableSync-Setup-X.Y.Z.exe` | Unsigned Windows per-user installer |
| `reMarkableSync-macOS.dmg` | Developer ID-signed and notarized macOS app |
| `reMarkableSync-Windows.zip` | Portable Windows bundle used by the WinGet manifests |
| `reMarkableSync-macOS.zip` | Portable macOS CLI bundle |

The [GitHub-only ZIP prerelease](RELEASE_CHECKLIST.md#github-only-zip-prerelease)
includes only the two portable ZIPs and their checksums. The macOS ZIP is
not notarized and Gatekeeper may block it from launching.

Windows CI installs the prior stable installer when available, upgrades to the
candidate, launches its CLI and status UI, and uninstalls it. If the prior release
has no installer, CI exercises a same-version reinstall. The unsigned Windows
installer is for manual installation. The opt-in updater in #42 requires a
trusted Authenticode signature and a configured signer pin.

## Overview

The RemarkableSync project provides a unified command-line tool:
- **RemarkableSync** - Backs up files from your reMarkable tablet via USB and converts notebooks to PDF with template support

The tool can be packaged as a standalone executable that doesn't require Python installation.

## Automated Builds (Recommended for Releases)

The project includes GitHub Actions workflows that automate the entire release process, including version bumping and building executables for all platforms.

### Automated Release with Version Bump (Easiest)

1. Go to "Actions" tab in your GitHub repository
2. Select "Create Release" workflow
3. Click "Run workflow"
4. Choose version bump type:
   - `patch` (1.0.0 → 1.0.1) for bug fixes
   - `minor` (1.0.0 → 1.1.0) for new features
   - `major` (1.0.0 → 2.0.0) for breaking changes
5. Click "Run workflow"

**What happens automatically:**
- Version in `remarkablesync/__version__.py` is updated and committed
- Git tag is created
- Installers and portable bundles are built and verified
- A GitHub Release draft is created with binaries and SHA-256 sidecars attached

### Manual Release Creation with Automated Builds

If you prefer to manage versions manually:

1. Update version in `remarkablesync/__version__.py`
2. Create a new tag (e.g., `v1.0.0`)
3. Push the tag: `git push origin v1.0.0`
4. Create a GitHub Release with that tag
5. The build workflow automatically triggers
6. Download the artifacts from the release page:
   - `RemarkableSync-Windows.zip`
   - `RemarkableSync-macOS.zip`

### Manual Build Workflow Trigger

You can also trigger just the build workflow manually:
1. Go to "Actions" tab in your repository
2. Select "Build Executables" workflow
3. Click "Run workflow"
4. Download artifacts from the workflow run

## Manual Local Builds

If you prefer to build locally or need custom modifications, follow these instructions.

### Prerequisites

#### For Building on macOS
- An Intel or Apple silicon Mac for the architecture you are building
- Python 3.11 and Xcode Command Line Tools
- Cairo and pkg-config from Homebrew

#### For Building on Windows
- Windows 10 or later
- Python 3.11 or higher installed from [python.org](https://www.python.org/downloads/)
- Make sure Python is added to PATH during installation

### Building Executables

#### macOS Build

From the repository root on macOS:

```bash
brew install cairo pkg-config
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -c requirements-constraints.txt --upgrade pip
python -m pip install -c requirements-constraints.txt \
  --build-constraint requirements-constraints.txt -r requirements.txt pyinstaller
release/build_macos.sh
```

The script builds `dist/RemarkableSync.app` and
`dist/reMarkableSync-macOS.dmg` for the build Python's architecture. It mounts
the image and tests the executable from a copy of the app in a path with
spaces. The Build Executables workflow uploads the disk image as
`reMarkableSync-macOS-DMG`. Local and pull request builds use PyInstaller's
ad-hoc signing and need no certificates. The Create Release workflow signs,
notarizes and staples the app and DMG with `release/sign_macos.sh`; see
[MACOS_SIGNING.md](MACOS_SIGNING.md) for the certificates and secrets it
needs. Publishing the DMG in GitHub Releases is tracked in #43.

From a logged-in macOS desktop session, run
`REMARKABLESYNC_SMOKE_GUI=1 release/build_macos.sh` to also launch the copied
app with a test configuration and exercise the watch worker's menu refresh
without connecting to a tablet.

#### Windows Build

1. Clone the repository and navigate to the project directory:
   ```cmd
   git clone https://github.com/JeffSteinbok/RemarkableSync.git
   cd RemarkableSync
   ```

2. Install dependencies:
   ```cmd
   pip install -r requirements.txt
   pip install pyinstaller
   ```

3. Build the executable:
   ```cmd
   pyinstaller --clean release\reMarkableSync.spec
   ```

4. The executable will be created in the `dist\` directory:
   - `dist\reMarkableSync\RemarkableSync.exe`

#### Windows Installer Build (Inno Setup)

The Windows installer wraps the PyInstaller one-folder bundle in a conventional
setup wizard.  Build it after the PyInstaller step above.

**Prerequisites**
- [Inno Setup 6.1+](https://jrsoftware.org/isdl.php) — or install via Chocolatey:
  ```cmd
  choco install innosetup
  ```

**Build a development installer** (shows an unsigned-build warning to users):
```cmd
iscc /DAppVersion=3.0.0 /DIsDev=1 release\windows-installer\setup.iss
python release\windows-installer\normalize_product_version.py RemarkableSync-Setup-3.0.0.exe 3.0.0
```

**Build the unsigned release installer**:
```cmd
iscc /DAppVersion=3.0.0 /DIsDev=0 release\windows-installer\setup.iss
python release\windows-installer\normalize_product_version.py RemarkableSync-Setup-3.0.0.exe 3.0.0
```

The compiled installer (`RemarkableSync-Setup-<version>.exe`) is placed in
the repository root. The normalization step removes Inno Setup's trailing
spaces from the textual `ProductVersion` before generating checksums.

**Installer features**
- Per-user installation under `%LocalAppData%\Programs\RemarkableSync` — no
  administrator rights required.
- Start Menu shortcut; optional desktop shortcut.
- Registered uninstaller (visible in *Apps & Features*).
- In-place upgrades — user data in `%APPDATA%\remarkablesync` (config, logs,
  credentials, backups) is **never** deleted by the installer or uninstaller.
- If the user had previously enabled *Run at startup* inside the app, the
  installer refreshes the Windows registry startup command to point at the
  new executable path.

## Testing the Executables

### macOS
```bash
# Show version
./dist/RemarkableSync --version

# Show help
./dist/RemarkableSync --help

# Test individual commands
./dist/RemarkableSync backup --help
./dist/RemarkableSync pdf --help
./dist/RemarkableSync sync --help
```

### Windows
```cmd
REM Show version
dist\RemarkableSync.exe --version

REM Show help
dist\RemarkableSync.exe --help

REM Test individual commands
dist\RemarkableSync.exe backup --help
dist\RemarkableSync.exe pdf --help
dist\RemarkableSync.exe sync --help
```

## Distributing to Users

### macOS Distribution

#### Option 1: ZIP Archive
1. Create a ZIP file with the executable:
   ```bash
   cd dist
   zip -r RemarkableSync-macOS.zip RemarkableSync
   ```

2. Share the ZIP file with users

#### DMG install and upgrade smoke test

Use a clean macOS test account or VM of the matching architecture. Python and
access to PyPI are unnecessary on the test machine.

1. Mount the DMG in Finder, drag **RemarkableSync** to **Applications**, and
   eject the disk image.
2. Open **RemarkableSync** from Applications. On first launch, choose
   **Copy Setup Command**, paste the command into Terminal, and complete the
   setup wizard. Use absolute paths for any custom backup or output folders.
   You can also run the wizard directly.

   ```bash
   /Applications/RemarkableSync.app/Contents/MacOS/RemarkableSync config
   ```

3. Open the app again. In the menu bar, open **Show Status**, change the
   **Sync Interval**, and try **Sync Now** with a configured tablet. Use
   **Open Log File** to confirm logging and **Quit** to stop watch mode.
4. With watch mode stopped, replace the app in Applications with a newer
   build from its DMG. Open it and verify the saved configuration, log
   history, and backups. Run a sync that uses a saved credential to confirm
   it still works. macOS may prompt to authorize the replacement app to
   access the existing Keychain item.
5. If enabled, turn off **Run at Startup** in the menu, quit, then move the
   app to Trash. Confirm your data is still present.

The per-user data folder is `~/Library/Application Support/remarkablesync`.
It holds `config.json`, new logs under `logs/`, and the default backup under
`backup/`. Custom backup paths stay where configured. Portable and CLI builds
continue logging under `~/Library/Caches/remarkablesync/logs`. SSH and AI
credentials stay in the user's macOS Keychain with the same service names.
Replacing or removing the bundle leaves these locations and entries intact.

Unsigned test images may be blocked by Gatekeeper when downloaded. Use a
local build, or the signed and notarized DMG from a Create Release run, for
the installation smoke test.

### Windows Distribution

1. Create a ZIP file with the executable:
   ```cmd
   cd dist
   powershell Compress-Archive -Path RemarkableSync.exe -DestinationPath RemarkableSync-Windows.zip
   ```

2. Share the ZIP file with users

**First Run Notice for Windows Users:**
- Windows SmartScreen may show a warning on first run
- Click "More info" then "Run anyway" to proceed
- This is normal for unsigned executables

## Usage for End Users

For detailed usage instructions, refer to the [README.md](README.md) file included with the distribution.

### Basic Usage

1. Connect your reMarkable tablet via USB
2. Run the executable:
   - **macOS**: Double-click `RemarkableSync` or run from Terminal
   - **Windows**: Double-click `RemarkableSync.exe` or run from Command Prompt

3. Default usage (backup + convert):
   ```bash
   # macOS
   ./RemarkableSync

   # Windows
   RemarkableSync.exe
   ```

4. The tool will:
   - Prompt for your reMarkable SSH password (found in Settings > Help)
   - Connect to your tablet at 10.11.99.1
   - Back up all changed files (including templates)
   - Convert notebooks updated in this backup to PDF

### Individual Commands

**Backup only:**
```bash
# macOS
./RemarkableSync backup -d ./my_backup --log-level DBG

# Windows
RemarkableSync.exe backup -d .\my_backup --log-level DBG
```

**Convert only:**
```bash
# macOS
./RemarkableSync pdf -d ./my_backup --log-level DBG

# Windows
RemarkableSync.exe pdf -d .\my_backup --log-level DBG
```

**Full sync with options:**
```bash
# macOS
./RemarkableSync sync --force-backup --force-convert --log-level DBG

# Windows
RemarkableSync.exe sync --force-backup --force-convert --log-level DBG
```

## Troubleshooting Build Issues

### PyInstaller Not Found
```bash
pip install pyinstaller
```

### Missing Dependencies
```bash
pip install -r requirements.txt
```

### Import Errors
- Check `RemarkableSync.spec` to ensure all modules are included in `hiddenimports`
- Add any missing modules from the `remarkablesync/` directory structure
- Common hidden imports needed:
  - `remarkablesync.backup`
  - `remarkablesync.converters`
  - `remarkablesync.commands`
  - `remarkablesync.utils`
  - `remarkablesync.template_renderer`

### Large Executable Size
- The executable includes Python runtime and all dependencies
- Typical size: 20-30 MB
- This is normal for self-contained applications with PDF rendering capabilities

### macOS Code Signing
Release builds are signed and notarized in CI. See
[MACOS_SIGNING.md](MACOS_SIGNING.md). Do not sign with `codesign --deep`,
which signs nested code incorrectly for notarization.

### Windows Code Signing (Optional)
For professional distribution, consider signing the executable with a code signing certificate.

## Advanced Build Options

### Building for Different Architectures

**macOS Universal Binary:**
```bash
# Build for both Intel and Apple Silicon
pyinstaller --target-arch universal2 RemarkableSync.spec
```

**Windows 32-bit:**
- Use 32-bit Python to build 32-bit executables

### Custom Icons

1. Create icon files:
   - macOS: `.icns` file (512x512 PNG converted using `iconutil`)
   - Windows: `.ico` file (256x256 PNG converted using online tools)

2. Update the spec files:
   ```python
   icon_file = 'path/to/icon.icns'  # macOS
   icon_file = 'path/to/icon.ico'   # Windows
   ```

### Debugging Build Issues

Build with debug mode:
```bash
pyinstaller --debug all RemarkableSync.spec
```

## Clean Up

Remove build artifacts:
```bash
# macOS/Linux
rm -rf build dist *.spec

# Windows
rmdir /s /q build dist
del *.spec
```

## File Size Optimization

The default builds include everything needed to run. To reduce size:

1. Use UPX compression (already enabled in spec files)
2. Exclude unnecessary modules in the spec file
3. Use `--onefile` option for a single executable (slower startup)

## Support

For issues or questions:
- Check the main README.md for usage instructions
- Review troubleshooting_guide.md for common problems
- Open an issue on GitHub: https://github.com/JeffSteinbok/RemarkableSync/issues
