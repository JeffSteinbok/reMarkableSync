"""Sync command implementation - backup and convert in one go."""

import logging
from pathlib import Path
from typing import Optional

from ..backup import ReMarkableBackup
from ..backup.connection import USB_HOST
from ..utils.logging import setup_logging
from . import TABLET_UNREACHABLE


def run_sync_command(
    backup_dir: Path,
    password: Optional[str] = None,
    log_level: str = "WRN",
    skip_templates: bool = False,
    force_backup: bool = False,
    force_convert: bool = False,
    host: str = USB_HOST,
    use_wifi: bool = False,
    use_cloud: bool = False,
    wifi_host: str = "",
    watch: bool = False,
    *,
    verify: bool = False,
) -> int:
    """Execute the sync command (backup + convert).

    This is the most common workflow: backup the tablet and then convert
    any notebooks that were updated during the backup.

    Args:
        backup_dir: Directory to store backup files
        password: SSH password for tablet
        log_level: Log verbosity (DBG/INF/WRN/ERR)
        skip_templates: Skip backing up template files
        force_backup: Force backup all files
        force_convert: Force convert all notebooks
        host: Tablet IP/hostname for USB connections
        use_wifi: Use Wi-Fi instead of USB
        use_cloud: Download from reMarkable Cloud
        wifi_host: Wi-Fi IP/hostname of the tablet
        watch: Skip the cycle if the tablet cannot be reached
        verify: Verify local backup file checksums.

    Returns:
        Exit code (0 for success, 1 for failure, TABLET_UNREACHABLE when waiting in watch mode)
    """
    import time as _time

    from ..config import get_log_dir, load_config, resolve_saved_directory

    log_dir = get_log_dir()
    setup_logging(log_level, log_dir=log_dir)
    _start_time = _time.monotonic()

    config = load_config()

    print("reMarkable Sync (Backup + Convert)")
    print("=" * 70)
    print(f"Backup directory: {backup_dir.absolute()}")

    if use_cloud:
        print("Connection mode: reMarkable Cloud")
    elif use_wifi:
        print(f"Connection mode: Wi-Fi ({wifi_host or 'auto-discover'})")
    else:
        print(f"Connection mode: USB ({host})")
    if not skip_templates:
        print("Template backup: Enabled")
    if force_backup:
        print("Force backup: All files will be backed up")
    if force_convert:
        print("Force convert: All notebooks will be converted")

    # ------------------------------------------------------------------
    # Backup + convert
    # ------------------------------------------------------------------
    backup_tool = ReMarkableBackup(
        backup_dir,
        password=password,
        host=host,
        use_wifi=use_wifi,
        use_cloud=use_cloud,
        wifi_host=wifi_host,
        pre_sync_command=config.get("pre_sync_command", "").strip(),
        post_sync_command=config.get("post_sync_command", "").strip(),
    )

    try:
        # Run backup with PDF conversion enabled
        success, _, _ = backup_tool.run_backup(
            force_convert_all=force_convert,
            convert_to_pdf=True,
            backup_templates=not skip_templates,
            force=force_backup,
            verify=verify,
        )

        elapsed = _time.monotonic() - _start_time
        mins, secs = divmod(int(elapsed), 60)

        if success:
            print()
            print("=" * 70)
            print("  Sync Summary")
            print("=" * 70)
            print(f"  Backup     : {backup_tool.files_dir}")
            if not skip_templates:
                print(f"  Templates  : {backup_tool.templates_dir}")
            _pdf_dir = resolve_saved_directory(config.get("pdf_dir"))
            if _pdf_dir and _pdf_dir.exists():
                print(f"  PDFs       : {_pdf_dir}")
            print(f"  Duration   : {mins}m {secs}s")
            print("=" * 70)

            # ------------------------------------------------------------------
            # Post-sync command
            # ------------------------------------------------------------------
            return 0
        elif watch and getattr(backup_tool.connection, "tablet_unreachable", False) is True:
            logging.info("Tablet is unreachable. Skipping this watch cycle.")
            return TABLET_UNREACHABLE
        else:
            print("\n[ERROR] Sync failed. Check logs for details.")
            return 1

    except KeyboardInterrupt:
        print("\n\n[INTERRUPTED] Sync interrupted by user")
        return 130
    except Exception as e:
        logging.exception("Unexpected error: %s", e)
        print(f"\n[ERROR] Unexpected error: {e}")
        return 1
