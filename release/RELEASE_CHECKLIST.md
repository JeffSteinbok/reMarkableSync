# Release Checklist

Use this checklist when creating a new release of RemarkableSync.

## Pre-Release Steps

- [ ] Test backup functionality with a real reMarkable tablet
- [ ] Test PDF conversion on sample notebooks
- [ ] Review and update documentation if needed
- [ ] Update CHANGELOG.md with new features and fixes (optional)

## Creating the release

Use [Create Release](https://github.com/JeffSteinbok/reMarkableSync/actions/workflows/release.yml)
from `main`. Check the version in `remarkablesync/__version__.py` and select
`patch`, `minor` or `major`. The workflow opens a `release/<version>` pull request
(`prerelease/<version>` for a ZIP prerelease) that changes only
`remarkablesync/__version__.py`. Approve workflows if prompted, check that the
version is right and merge it once all required checks pass. Exact version bumps
defer tests and executable builds to the merged commit.

Merging starts [Publish Release](https://github.com/JeffSteinbok/reMarkableSync/actions/workflows/publish-release.yml).
It verifies the merge of that release PR and tests the exact commit on Linux,
macOS and Windows with Python 3.11, 3.12 and 3.13. All nine jobs must pass
before tagging. Stable releases also require both signing credential checks.
Both platforms must build and verify their artifacts from the tag before either
kind of draft can be created. A draft still consumes the version. A later stable
release needs a new version and tag.

### Stable release (default)

- [ ] Leave `zip_prerelease` unchecked and confirm that the
      [Windows](WINDOWS_SIGNING.md) and [Apple](MACOS_SIGNING.md)
      signing credentials are available.
- [ ] Run the workflow and merge the PR. Verify the draft contains the signed Windows installer,
      signed and notarized macOS DMG, both portable ZIPs and four matching
      SHA-256 sidecars before publishing.
- [ ] [Verify both Windows signatures](WINDOWS_SIGNING.md#release-gates)
      against the approved certificate before publishing.

### GitHub-only ZIP prerelease

- [ ] For v4.0.0 from v3.1.2, choose `version_bump=major` and explicitly enable
      `zip_prerelease=true`. Run only when authorized to merge the version bump and create its tag.
- [ ] Confirm both portable ZIP smoke tests passed. The installer and both
      platforms' signing jobs must be skipped. The Windows ZIP is unsigned.
      The macOS ZIP has no Developer ID signature or notarization. Gatekeeper may block launch.
- [ ] Check the draft has exactly four uploaded assets, the Windows and macOS
      ZIPs and their two sidecars. Download all four to one directory and run
      `shasum -a 256 -c reMarkableSync-Windows.zip.sha256 reMarkableSync-macOS.zip.sha256`.
- [ ] Retain the macOS warning and keep **Set as a pre-release** checked and
      **Set as the latest release** off. Leave the draft unpublished until
      approved. Publishing as a prerelease skips PyPI and Homebrew.
      Never promote this draft to stable.

## Release Notes Template

```markdown
## RemarkableSync v1.0.0

### What's New
- New feature 1
- New feature 2
- Improvement to existing feature

### Bug Fixes
- Fixed issue #123
- Fixed problem with...

### Platform Support
This release includes pre-built executables for:
- ✅ Windows 10/11 (64-bit)
- ✅ macOS 10.13+ (Intel and Apple Silicon)
- ✅ Linux (Ubuntu 20.04+)

### Installation

**For Non-Technical Users:**
1. Download the appropriate package for your platform:
   - Windows: `RemarkableSync-Windows.zip`
   - macOS: `RemarkableSync-macOS.zip`
   - Linux: `RemarkableSync-Linux.tar.gz`
2. Extract the archive
3. Follow the instructions in `QUICK_START.md`

**For Developers:**
See [BUILD_EXECUTABLES.md](BUILD_EXECUTABLES.md) for build instructions.

### Requirements
- reMarkable tablet (v1 or v2)
- USB connection to computer
- SSH password from tablet (Settings → Help)

### Known Issues
- List any known limitations or issues

### Support
- [Documentation](https://github.com/JeffSteinbok/RemarkableSync)
- [Report Issues](https://github.com/JeffSteinbok/RemarkableSync/issues)
```

## Post-Release Steps

- [ ] Announce release on relevant platforms
- [ ] Monitor issue tracker for bug reports
- [ ] Update project documentation if needed

## Troubleshooting Failed Builds

If automated builds fail:

1. Check GitHub Actions logs for error messages
2. Common issues:
   - Missing dependencies in requirements.txt
   - Import errors in spec files
   - Platform-specific path issues
3. Fix issues and create a new patch release

## Manual Build Release (Fallback)

If automated builds are unavailable:

1. Build on each platform manually:
   ```bash
   # macOS
   ./build_macos.sh
   
   # Windows
   build_windows.bat
   
   # Linux
   ./build_macos.sh  # Same script works
   ```

2. Create distribution packages:
   ```bash
   # Package for distribution
   zip -r RemarkableSync-macOS.zip dist/ QUICK_START.md README.md
   ```

3. Upload manually to GitHub release

## Version Numbering

Follow semantic versioning (MAJOR.MINOR.PATCH):
- MAJOR: Breaking changes
- MINOR: New features (backward compatible)
- PATCH: Bug fixes

Examples:
- `v1.0.0` - Initial stable release
- `v1.1.0` - Added new converter support
- `v1.1.1` - Fixed connection bug
