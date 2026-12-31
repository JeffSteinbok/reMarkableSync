# Development Guide

## How It Works

1. **Connect** to tablet via SSH (USB or Wi-Fi)
2. **Discover** notebooks in `/home/root/.local/share/remarkable/xochitl/`
3. **Backup** changed files incrementally via SCP
4. **Convert** .rm files → SVG (via rmc) → PDF with template backgrounds
5. **Rasterise** PDF pages to PNG images
6. **Transcribe** handwriting via AI vision model
7. **Clean up** raw text into structured Markdown via LLM
8. **Export** Markdown files with frontmatter + embedded images

Only changed notebooks are processed on each run.

## Source Directory Structure

```
RemarkableSync/
├── reMarkableSync.py           # CLI entry point (click commands)
├── remarkablesync/
│   ├── ai/                     # AI provider abstraction
│   │   ├── base_provider.py    # BaseAIProvider ABC, error classes, prompt templates
│   │   ├── github_models_provider.py  # GitHub Models (OpenAI-compatible)
│   │   └── claude_provider.py  # Anthropic Claude
│   ├── commands/               # CLI command implementations
│   │   ├── config_command.py   # Interactive setup wizard
│   │   ├── pipeline.py         # Full sync pipeline (backup → PDF → MD)
│   │   ├── watch_command.py    # Watch mode (periodic re-sync)
│   │   ├── backup_command.py   # Backup-only command
│   │   ├── convert_command.py  # PDF conversion command
│   │   └── sync_command.py     # Legacy sync command
│   ├── ocr/
│   │   └── ocr_engine.py      # PDF → images → AI transcription
│   ├── utils/
│   │   ├── console.py         # Rich console output helpers
│   │   └── logging.py         # Logging configuration
│   ├── auth/                   # SSH/device authentication
│   ├── backup/                 # Tablet file discovery and SCP
│   ├── converters/             # .rm → SVG → PDF conversion
│   ├── config.py              # Config load/save, defaults
│   ├── keyring_store.py       # System keyring wrapper for secrets
│   ├── hybrid_converter.py    # Notebook structure organiser
│   ├── pdf_md_converter.py    # MarkdownExporter (PDF → per-page MD)
│   ├── rm_pdf_converter.py    # .rm file → PDF converter
│   └── template_renderer.py   # reMarkable template backgrounds
├── tests/                      # pytest test suite
├── requirements.txt            # Runtime dependencies
├── requirements-dev.txt        # Dev/test dependencies
└── pyproject.toml              # Project metadata and tool config
```

## Output Directory Structure

```
# Internal backup data (AppData by default)
<backup_dir>/
├── Notebooks/              # Raw notebook files and metadata
├── Templates/              # Template files from device
├── PagePDFs/               # Cached per-page PDFs
└── sync_metadata.json      # Sync state

# Machine-local runtime (%LOCALAPPDATA%\remarkablesync on Windows)
<runtime_dir>/
├── locks/
│   └── [backup path hash]/ # Process and sync locks, never cloud-synced
└── logs/
    └── remarkablesync.log  # Current log and rotated backups

# PDF output (Documents by default)
<pdf_dir>/
└── [folder hierarchy]/
    └── Notebook Name.pdf

# Markdown output (Documents by default)
<output_dir>/
└── [folder hierarchy]/
    └── Notebook Name/
        ├── 001 - Title.md
        ├── 002 - 2024-08-27 - Meeting Notes.md
        ├── 003.md
        └── _images/
            ├── page_001.png
            ├── page_002.png
            └── page_003.png
```

## Pull request checks

For code changes, CI runs lint and tests Python 3.11, 3.12 and 3.13 on Linux.
macOS and Windows each test 3.11, the interpreter used for executable builds
and Windows coverage reporting. Normal code pushes to `main` still test all
nine combinations. A new PR revision supersedes earlier runs for that PR.

**Build Executables** runs both desktop builds for changes to the CLI entry
point, package metadata, bundled resources, vendored code, runtime or build
dependencies (including shared constraints), installer scripts or build automation.
Changes to `remarkablesync/commands/watch_command.py`, `remarkablesync/config.py`
or `remarkablesync/update_installer.py` also trigger both builds because these
modules behave differently inside a PyInstaller bundle. The same path rules
apply to Dependabot. Changes confined to other application logic, tests,
dev requirements or PyPI publishing tools skip executable builds.
Use the [manual build](release/BUILD_EXECUTABLES.md#manual-build-workflow-trigger)
to check changes such as new dynamic imports that may affect PyInstaller.

Documentation-only changes and exact version bumps skip lint and tests on the
PR. The required `ci-gate`, `build-windows` and `build-macos` checks still report
on every PR. [Publish Release](release/RELEASE_CHECKLIST.md#creating-the-release)
tests the verified merge and builds both platforms before creating a draft.

## Running Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q --ignore=tests/test_wifi_connection.py
```

## Linting

```bash
ruff check .
ruff check --fix .   # auto-fix
```

## macOS Release Signing

Release builds of the macOS app and DMG are signed with a Developer ID
certificate, notarized and stapled in the Publish Release workflow. See
[release/MACOS_SIGNING.md](release/MACOS_SIGNING.md) for the certificates,
App Store Connect API key and `macos-release` environment secrets the
repository owner must set up.
