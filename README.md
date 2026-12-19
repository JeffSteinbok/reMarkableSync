<h1><img src="https://raw.githubusercontent.com/JeffSteinbok/reMarkableSync/main/docs/logo.png" height="32" style="vertical-align: middle;"> reMarkableSync</h1>

![reMarkableSync](https://raw.githubusercontent.com/JeffSteinbok/reMarkableSync/main/githubSocial.png)

[![GitHub](https://img.shields.io/badge/GitHub-reMarkableSync-blue?logo=github)](https://github.com/JeffSteinbok/reMarkableSync)
[![GitHub release](https://img.shields.io/github/v/release/JeffSteinbok/reMarkableSync)](https://github.com/JeffSteinbok/reMarkableSync/releases)
[![CI](https://github.com/JeffSteinbok/reMarkableSync/actions/workflows/ci.yml/badge.svg)](https://github.com/JeffSteinbok/reMarkableSync/actions/workflows/ci.yml)
[![Build Executables](https://github.com/JeffSteinbok/reMarkableSync/actions/workflows/build-executables.yml/badge.svg)](https://github.com/JeffSteinbok/reMarkableSync/actions/workflows/build-executables.yml)
[![PyPI version](https://img.shields.io/pypi/v/remarkablesync.svg)](https://pypi.org/project/remarkablesync/)
[![Homebrew](https://img.shields.io/badge/Homebrew-remarkablesync-FBB040?logo=homebrew)](https://github.com/JeffSteinbok/homebrew-remarkablesync)
[![Website](https://img.shields.io/badge/Website-jeffsteinbok.github.io-blue?logo=github-pages)](https://jeffsteinbok.github.io/reMarkableSync/)

A comprehensive Python toolkit for backing up reMarkable tablet notebooks, converting them to PDF, and transcribing handwriting to Markdown with AI — over USB or Wi-Fi.

> reMarkableSync is not affiliated with, endorsed by, or sponsored by reMarkable AS. reMarkable is a registered trademark of reMarkable AS.

> [!IMPORTANT]
> Known device support:
> - **reMarkable 2** — confirmed working and the primary device tested
> - **reMarkable Paper Pro** — expected to work, but SSH must be enabled through developer mode, which currently requires a factory reset
> - **reMarkable 1** — not currently verified; compatibility is not guaranteed
>
> AI handwriting-to-text features work with **GitHub Copilot**, **Claude** (Anthropic), or **Google Gemini** (free tier available).

## Device Compatibility

| Device | Status | Caveats |
|--------|--------|---------|
| **reMarkable 2** | Known to work | This is the primary device used for testing. |
| **reMarkable Paper Pro** | Known to work with setup caveat | SSH access must be enabled through developer mode, and enabling developer mode currently requires a factory reset. |
| **reMarkable 1** | Not currently verified | Compatibility is not guaranteed until it has been tested directly. |

## Features

- **USB, Wi-Fi & cloud sync** — use the tablet directly or sync without it through the cloud
- **Incremental backup** — only downloads files that have changed (tracked by size, mtime, and MD5)
- **PDF conversion** — v4, v5, and v6 .rm formats with template backgrounds, folder hierarchy preserved
- **AI handwriting recognition** — send page images to GitHub Copilot, Claude, or Google Gemini
- **Markdown export** — one `.md` file per notebook page, with YAML frontmatter and optional embedded page images
- **Watch mode** — automatic periodic sync with system-tray status icon and run-at-startup option
- **Secure credential storage** — SSH password and AI tokens stored in your system keyring

## Supported AI Providers

| Provider | Description | API Key |
|----------|-------------|---------|
| **GitHub Copilot** | Uses the GitHub Copilot API with your Copilot account. | Automatic via GitHub login |
| **Google Gemini** | Gemini 2.5 Flash/Pro models. Free tier available. | [Get API key](https://aistudio.google.com/apikey) |
| **Claude** | Anthropic's Claude models. Requires paid API access. | [Get API key](https://console.anthropic.com/) |

## Quick Start

### 1. Install

```bash
# macOS (Homebrew)
brew tap jeffsteinbok/remarkablesync && brew install remarkablesync

# Python 3.11–3.13 (macOS, Windows, Linux)
pip install remarkablesync

# Or download a macOS or Windows executable from the Releases page
```

On Linux, install into a virtual environment with `python3 -m venv .venv`,
activate it with `source .venv/bin/activate`, then run the pip command above.
For saved credentials, use a system keyring available to your user session.

### 2. Run the configuration wizard

```bash
reMarkableSync config
```

The wizard walks you through:

| Setting | Default |
|---------|---------|
| **Connection mode** | USB, Wi-Fi, or reMarkable Cloud |
| **SSH password** | Saved to system keyring |
| **Backup directory** | `<AppData>/remarkablesync/backup` (internal sync data) |
| **PDF output** | `~/Documents/reMarkableSync/PDF` |
| **Markdown output** | `~/Documents/reMarkableSync/Markdown` |
| **AI provider** | GitHub Copilot, Claude, or Google Gemini |
| **AI token** | Stored securely in system keyring |
| **Folders** | Choose which tablet folders to sync (or all) |

> [!TIP]
> **Multi-device setup:** Use the folder filter to sync different tablet folders to different computers — e.g., sync your "Work" folder to your work PC and "Home" to your personal machine. Each machine gets its own config.

### 3. Run it

```bash
reMarkableSync watch
```

Watch uses your configured sync stages and interval. On the first run, it asks you to choose an interval if you have neither saved one nor supplied `--interval`. Check your output directories after a sync.

On headless Linux systems, run watch in the foreground without a tray icon.

```bash
reMarkableSync watch --foreground --no-systray --interval 30
```

### 4. Set it to run at startup

Once you're happy with the output, enable run-at-startup from the menu bar or system tray icon (or via the watch command). reMarkableSync will sync your tablet automatically in the background whenever your computer is on.

> [!TIP]
> **Obsidian users:** Point the Markdown output directory at a folder inside your Obsidian vault. Your handwritten notes appear as searchable Markdown with embedded page images. Pair with [Obsidian OneDrive Sync](https://github.com/JeffSteinbok/obsidian-onedrive) to sync your vault across devices.

## AI Provider Setup

The configuration wizard lets you select a provider and model and saves credentials in the system keyring. The required SDKs are installed with the package.

| `--ai-provider` | Authentication | Default model |
|-----------------|----------------|---------------|
| `github` | Sign in with a GitHub account that has Copilot access. The wizard uses a device code, and the provider exchanges the GitHub token for a Copilot API token. You can also supply a Copilot-compatible token via `GITHUB_TOKEN`. | The wizard prefers `gpt-5-mini` when available. The provider defaults to `claude-sonnet-4.5` when no model is set. |
| `claude` | Paste an [Anthropic API key](https://console.anthropic.com/settings/keys) into the wizard or set `ANTHROPIC_API_KEY`. | `claude-sonnet-4-6` |
| `google` or `gemini` | Paste a [Google AI Studio API key](https://aistudio.google.com/apikey) into the wizard or set `GOOGLE_API_KEY`. | `gemini-2.5-flash` |

When AI OCR is enabled, reMarkableSync renders notebook pages as images and sends them to the selected provider for transcription. `--no-images` only controls image embedding in the Markdown export. To keep page images local during export, disable AI OCR with `md --no-ai-ocr`.

## Usage

After running `config`, most users only need `watch`. For one-off or scripted use:

```bash
# Default: backup and PDF conversion, plus Markdown if OCR is configured
reMarkableSync

# Full pipeline: backup + PDF + AI OCR + Markdown
reMarkableSync md --with-backup --with-pdf

# Individual steps
reMarkableSync backup          # backup only
reMarkableSync pdf             # PDF conversion only (from existing backup)
reMarkableSync md              # Markdown export only (from existing PDFs)

# Watch mode (periodic sync)
reMarkableSync watch           # uses saved config for interval, dirs, AI

# Check for updates
reMarkableSync check-update
```

### Updating a bundled installation

Run `reMarkableSync check-update --install` from a terminal to review the latest
release and confirm the download. On macOS, run
`"/Applications/RemarkableSync.app/Contents/MacOS/RemarkableSync" check-update --install`
if the app is installed in Applications. On Windows, use the installed
`RemarkableSync.exe` with the same arguments.

Quit any other reMarkableSync instances before installing. On Windows, the
setup wizard opens after the update command exits. On macOS, Finder opens the
verified disk image. Quit the existing app, keep a copy of it for rollback,
and drag the new app to Applications. Eject the image after use, then delete
the temporary download at the path printed by the update command.

An interrupted download or failed verification leaves your current installation
in place. If the new macOS app fails to launch, quit it and restore the copy of
the previous app. On Windows, the updater saves a recovery copy before it
starts Setup. If Setup fails, the updater prints the path to the copy of the
previous executable. If you need to revert a completed Windows upgrade, use
the previous trusted installer. Installer updates preserve
`%APPDATA%\remarkablesync` and `~/Library/Application Support/remarkablesync`.

Set `REMARKABLESYNC_DISABLE_UPDATE_INSTALL=1` in a managed environment to
disable installer handoff. `check-update` still reports new releases. If
GitHub is blocked or unavailable, check your connection or configured HTTPS
proxy and retry.

### Command Line Options

Run the command's help for its current options.

```bash
reMarkableSync --help
reMarkableSync backup --help
reMarkableSync pdf --help
reMarkableSync sync --help
reMarkableSync md --help
reMarkableSync watch --help
```

- **Logging** — use `-l DBG` or `--log-level DBG` after the subcommand for debug output.
- **Connection** — `backup`, `sync`, `md`, and `watch` accept `--host`, `--wifi`, `--wifi-host`, and `--cloud`.
- **Backup** — `backup --force` and `sync --force-backup` bypass incremental backup checks. For Markdown, use `md --with-backup --force-backup`.
- **PDF** — `pdf --output-dir PATH` overrides the saved PDF directory. Use `--force-all` to reconvert all notebooks or `--notebook NAME` to select one by name or UUID.
- **Markdown** — `md --vault-dir PATH` overrides the saved Markdown directory. Use `--ai-provider` and `--ai-model` to override the configured provider and model. `--tags` takes comma-separated tags and defaults to `reMarkable`.
- **Watch** — `watch --interval N` overrides the saved interval in minutes. Use `--foreground` to stay attached to the terminal and `--no-systray` to hide the status icon.

Update notifications appear automatically (checked once per day).

When you run reMarkableSync without a subcommand and Markdown export is enabled, `reMarkable_AI_KEY` takes precedence over the saved key. If the environment variable is unset and Google is the configured provider, reMarkableSync reads the saved Google API key from the system keyring.

## Wi-Fi Connection

The config wizard can enable Wi-Fi SSH on your tablet automatically via USB. If you prefer to do it manually:

1. Connect tablet via USB and SSH into `10.11.99.1`
2. Run `rm-ssh-over-wlan on`
3. Find the IP: `ip addr show wlan0`
4. Use that IP in the config wizard or `--wifi-host`

> [!TIP]
> Assign a static DHCP lease to your tablet in your router so the IP doesn't change.

## Cloud Connection

Cloud mode downloads the same raw notebook structure used by device backups and stores its
device token in the system keyring. It is read-only and never uploads, renames, moves, or
deletes cloud content.

To configure it:

1. Run `reMarkableSync config` and select **Cloud**.
2. Open <https://my.remarkable.com/device/desktop/connect>.
3. Sign in and create a code for a new desktop app.
4. Enter the 8-character code in the wizard.
5. The wizard verifies access and stores the resulting device token in the system keyring.
6. Choose how missing cloud files should be handled:
   - **Ignore missing files** and keep the local backup (default).
   - **Treat them as deleted** by moving previously cloud-synced files into a timestamped
     `Cloud Archive` directory. Nothing is permanently deleted.
7. Optionally wait for the cloud folder list and select which folders to sync.

The pairing code is temporary and is not stored. Future runs reuse the keyring token.

Without a Connect subscription, files inactive for more than 50 days may stop appearing in
the cloud until opened again on the tablet. A missing cloud item is therefore treated as
unavailable, **not deleted**: cloud sync only adds or updates files and never removes an
existing local backup. Built-in system templates are only available through device sync.

The wizard explains the tradeoffs before asking:

| Mode | Advantages | Limitations |
|------|------------|-------------|
| **USB** | Most reliable direct connection; includes built-in templates | Requires a cable and SSH/developer access |
| **Wi-Fi** | No cable required; includes built-in templates | Requires the same network and Wi-Fi SSH |
| **Cloud API** | Works without the tablet nearby | Slower, no system templates, and potentially incomplete without Connect |

## Generated Markdown Format

Each notebook becomes a folder with one Markdown file per page:

```markdown
---
title: "My Meeting Notes"
source: reMarkable
remarkable_id: xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
notebook: Work
folder: Work/Meetings
page: 1
remarkable_page_id: yyyyyyyy-yyyy-yyyy-yyyy-yyyyyyyyyyyy
created: 2025-01-15
ai_provider: GitHubCopilotProvider
ai_model: gpt-5-mini
tags:
  - reMarkable
---

## Action Items

- **Follow up** with Alice on the Q1 plan
- Schedule review for next Friday

![page 1](_images/page_yyyyyyyy-yyyy-yyyy-yyyy-yyyyyyyyyyyy.png)
```

By default, each note ends with the full page image stored in a `_images/` subfolder next to the Markdown file.

Notebooks whose names resolve to the same path now get separate PDF and Markdown
outputs. Older shared PDFs and Markdown folders stay in place so you can review
and clean them up manually.

Exports from older versions are left in place. You can delete older duplicates by hand.

### Inline drawings and photos in Obsidian

Run `reMarkableSync md --inline-images` to re-export existing pages with figures between paragraphs. For future syncs, set `"inline_images": true` in `config.json`. Leave image embedding enabled. The `--no-images` flag disables both page and inline images.

In Obsidian, open **Settings → Files and links** and choose **In subfolder under current folder** for new attachments. Inline export reads the subfolder name from the enclosing vault’s `.obsidian/app.json`. For example, with **Subfolder name** set to `Art`, the note might look like this.

```markdown
Proposed layout

![figure 1](Art/figure_yyyyyyyy-yyyy-yyyy-yyyy-yyyyyyyyyyyy_001.png)

Changes for next week
```

Other vault settings fall back to `_images/`. To choose a specific subfolder for either export mode, set `"attachment_folder": "My Art"` in `config.json`. Use a relative path below the note directory. Re-exporting leaves old attachments in place.

The OCR provider estimates figure boundaries and reading order on each rendered notebook page. Crops are PNGs, so they can include labels or page ruling. Check the results for missed or clipped figures, especially where handwriting overlaps a drawing. Only content visible in the converted PDF can be included. Without AI OCR, with missing or invalid figure coordinates, or with only a merged multi-page PDF, inline export appends full page images instead.

## Troubleshooting

| Problem | Fix |
|---------|-----|
| Can't connect via USB | Verify cable, ping `10.11.99.1`, check SSH password |
| Can't connect via Wi-Fi | Same network? Try `ping remarkable.local` or use `--wifi-host <ip>` |
| AI OCR returns errors | Check API key/token, check the configured model and provider rate limits |
| Empty Markdown files | AI provider may have failed — check log file for details |
| Watch lock error | Quit the existing watcher from its status icon; locks are stored locally, outside the backup |
| Permission errors | Ensure output directories are writable; run as admin on Windows if needed |

For any issue, re-run your command with `--log-level DBG` to get detailed output. See [How to get DEBUG logs](docs/debug-logs.md) for details and the [connection troubleshooting guide](troubleshooting_guide.md) for SSH diagnostic steps.

## Acknowledgements

reMarkableSync is built on top of these excellent open-source projects:

| Library | Role |
|---------|------|
| [remarkapy](https://pypi.org/project/remarkapy/) | Provides reMarkable Cloud authentication and downloads |
| [rmc](https://github.com/ricklupton/rmc) | Converts reMarkable v6 `.rm` files to SVG |
| [svglib](https://github.com/deeplook/svglib) | Converts SVG to ReportLab drawings |
| [ReportLab](https://github.com/MrBitBucket/reportlab-mirror) | Renders drawings and templates to PDF |
| [pypdf](https://github.com/py-pdf/pypdf) | Merges and overlays PDF pages |
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF) | Rasterises PDF pages to images for AI OCR |
| [Pillow](https://github.com/python-pillow/Pillow) | Image processing and manipulation |

## Security

- SSH passwords, cloud device tokens, and AI tokens are stored in your **system keyring**
- USB and Wi-Fi stay on the local network; cloud mode connects to reMarkable's servers
- Config file at `<AppData>/remarkablesync/config.json` contains only non-secret settings
