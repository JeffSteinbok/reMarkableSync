"""Markdown sync command implementation.

Chains the full pipeline:
  1. Backup from tablet (optional)
  2. Convert notebooks to PDF (optional)
  3. OCR / AI handwriting transcription
  4. Export Markdown notes to the output directory
"""

import logging
from pathlib import Path
from typing import Dict, List, Optional

from ..backup import ReMarkableBackup
from ..backup.connection import USB_HOST
from ..rm_pdf_converter import run_conversion
from ..utils import BackupManifest, write_manifest
from ..utils.console import print_error, print_success, print_warn
from ..utils.logging import setup_logging
from . import TABLET_UNREACHABLE
from .pending_watch import PendingWatch


def run_pipeline(
    backup_dir: Path,
    output_dir: Path,
    password: Optional[str] = None,
    log_level: str = "WRN",
    skip_backup: bool = False,
    skip_convert: bool = False,
    force_backup: bool = False,
    force_convert: bool = False,
    force_export: bool = False,
    ai_provider: str = "",
    ai_model: str = "",
    ai_api_key: str = "",
    use_ai_ocr: bool = True,
    notebook_filter: Optional[str] = None,
    page_filter: Optional[int] = None,
    tags: str = "reMarkable",
    embed_images: bool = True,
    host: str = USB_HOST,
    use_wifi: bool = False,
    use_cloud: bool = False,
    wifi_host: str = "",
    watch: bool = False,
    *,
    verify: bool = False,
    inline_images: Optional[bool] = None,
) -> int:
    """Run the full pipeline: backup → PDF → OCR/AI → Markdown export.

    Args:
        backup_dir: RemarkableSync backup directory.
        output_dir: Root of the Markdown output directory.
        password: SSH password for tablet.
        log_level: Log verbosity (DBG/INF/WRN/ERR).
        skip_backup: Skip the tablet backup stage.
        skip_convert: Skip the PDF conversion stage.
        force_backup: Force full backup (ignore incremental state).
        force_convert: Force convert all notebooks.
        force_export: Re-export all notes even if unchanged.
        ai_provider: AI provider name (``"claude"`` / ``"github"``).
        ai_model: Override the default model for the chosen provider.
        ai_api_key: API key (falls back to env-vars when empty).
        use_ai_ocr: Use AI vision for handwriting recognition.
        tags: Comma-separated tags to add to every note's frontmatter.
        embed_images: Embed page image attachments in notes.
        inline_images: Ask OCR to locate figures, falling back to the saved setting.
        host: Tablet USB IP/hostname.
        use_wifi: Use Wi-Fi connection.
        use_cloud: Download from reMarkable Cloud.
        wifi_host: Wi-Fi IP/hostname.
        watch: Resume pending work and skip cycles when the tablet is offline.
        verify: Verify local backup file checksums.

    Returns:
        Exit code (0 for success, 1 for failure, TABLET_UNREACHABLE when waiting in watch mode).

    Raises:
        ValueError: If watch is combined with forced conversion or export.
    """
    if watch and (force_convert or force_export):
        raise ValueError(
            "Watch mode requires incremental conversion and export (disable force flags)"
        )

    import time as _time

    from ..config import get_log_dir, load_config, resolve_saved_directory

    log_dir = get_log_dir()
    setup_logging(log_level, log_dir=log_dir)
    _start_time = _time.monotonic()

    config = load_config()

    pdf_output_dir = resolve_saved_directory(config.get("pdf_dir"))
    if not pdf_output_dir:
        print("[ERROR] No PDF directory configured. Run 'reMarkableSync config' first.")
        return 1
    folder_filter = config.get("folders", []) or None
    pending = PendingWatch(backup_dir) if watch else None

    if use_cloud:
        conn_label = "reMarkable Cloud"
    elif use_wifi:
        conn_label = f"Wi-Fi ({wifi_host or 'auto-discover'})"
    else:
        conn_label = f"USB ({host})"

    print()
    print("=" * 70)
    print("  reMarkable -> Markdown Export")
    print("=" * 70)
    if not skip_backup:
        print(f"  * Backup via {conn_label} to {backup_dir.absolute()}")
    if not skip_convert:
        print(f"  * Export PDFs to {pdf_output_dir.absolute()}")
    if use_ai_ocr and ai_provider:
        print(f"  * Export Markdown using {ai_provider} to {output_dir.absolute()}")
    else:
        print(f"  * Export Markdown to {output_dir.absolute()}")
    print("=" * 70)

    # ------------------------------------------------------------------
    # Stage 1: Backup
    # ------------------------------------------------------------------
    pre_sync_cmd = config.get("pre_sync_command", "").strip()
    post_sync_cmd = config.get("post_sync_command", "").strip()
    updated_uuids: set = set()
    updated_pages: dict = {}

    if not skip_backup:
        print("\n[1/3] Backing up tablet...")

        backup_tool = ReMarkableBackup(
            backup_dir,
            password=password,
            host=host,
            use_wifi=use_wifi,
            use_cloud=use_cloud,
            wifi_host=wifi_host,
            pre_sync_command=pre_sync_cmd,
            post_sync_command=post_sync_cmd,
        )
        backup_ok = False
        try:
            backup_callbacks = {"on_updated": pending.add_backup} if pending is not None else {}
            success, updated_uuids, updated_pages = backup_tool.run_backup(
                backup_templates=True,
                force=force_backup,
                verify=verify,
                **backup_callbacks,
            )
            if (
                watch
                and not success
                and getattr(backup_tool.connection, "tablet_unreachable", False) is True
            ):
                logging.info("Tablet is unreachable. Skipping this watch cycle.")
                return TABLET_UNREACHABLE
            if not success:
                print_error("  ERR - Backup failed.")
            else:
                print_success(f"  OK - Backed up ({len(updated_uuids)} notebooks updated)")
                backup_ok = True
        except Exception as exc:  # noqa: BLE001
            logging.exception("Backup error: %s", exc)
            print_error(f"  ERR - Backup failed: {exc}")

        if not backup_ok:
            return 1
    else:
        print("\n[1/3] Backup skipped (enable with --with-backup)")

    def discover_notebooks():
        from ..hybrid_converter import find_notebooks, organize_notebooks_by_structure

        # Discover notebooks and their folder paths
        all_items = find_notebooks(backup_dir)
        if getattr(all_items, "scan_failed", False):
            print_error("  ERR - Could not scan the notebook inventory. See the log for details.")
            return None
        if not all_items:
            print("      No notebooks found in backup directory. Continuing to post-sync step.")

        org = organize_notebooks_by_structure(all_items, backup_dir)
        inventory = org["documents_to_convert"]
        notebooks = inventory

        # Filter by selected folders from config
        if folder_filter:
            include_root = "(Root)" in folder_filter
            real_folders = [f for f in folder_filter if f != "(Root)"]
            notebooks = [
                nb
                for nb in notebooks
                if (include_root and not nb.get("folder_path", ""))
                or (nb.get("folder_path", "") and nb["folder_path"].split("/")[0] in real_folders)
            ]

        # Filter by notebook name/UUID if specified
        if notebook_filter:
            notebooks = [
                nb
                for nb in notebooks
                if nb["uuid"] == notebook_filter or nb["name"] == notebook_filter
            ]
            if not notebooks:
                print(f"  Notebook not found: {notebook_filter}")

        return notebooks, inventory, getattr(all_items, "live_uuids", None)

    # ------------------------------------------------------------------
    # Stage 2: PDF conversion
    # ------------------------------------------------------------------
    converted_pages: Optional[Dict[str, List[Path]]] = None  # None = run on all

    if pending is not None and (pending.pdf or pending.markdown):
        discovery = discover_notebooks()
        if discovery is None:
            return 1
        notebooks, inventory, live_uuids = discovery
        pending.retain_notebooks({nb["uuid"] for nb in notebooks})
        pending.restore_missing_pages(backup_dir / "PagePDFs")
    conversion_ok = True
    if not skip_convert and (pending is None or pending.pdf):
        print("\n[2/3] Converting notebooks to PDF...")

        try:
            conversion_callbacks = {}
            pdf_uuids = updated_uuids if not force_convert and not skip_backup else None
            pdf_pages = None if force_convert else updated_pages
            if pending is not None:
                pdf_uuids = set(pending.pdf)
                pdf_pages = {
                    uuid: None if pages is None else set(pages)
                    for uuid, pages in pending.pdf.items()
                }
                conversion_callbacks = {
                    "on_notebook_converted": pending.finish_pdf,
                    "on_page_rendered": pending.finish_render,
                    "rendered_pages": pending.rendered,
                    "merge_baseline": pending.merge_baseline,
                }
            conversion_ok, converted_pages, merged_pdfs = run_conversion(
                backup_dir=backup_dir,
                output_dir=pdf_output_dir,
                verbose=log_level,
                updated_uuids=pdf_uuids,
                updated_pages=pdf_pages,
                folder_filter=folder_filter,
                notebook_filter=notebook_filter,
                **conversion_callbacks,
            )
            if not conversion_ok:
                logging.error("PDF conversion failed.")
                print_error("  ERR - PDF conversion failed. See the log for page errors.")
                if pending is None:
                    return 1
            else:
                print_success("  OK - PDF conversion done")
            all_page_pdfs = sorted(p for pages in converted_pages.values() for p in pages)
            write_manifest(backup_dir, BackupManifest.UPDATED_PDF_PAGES, all_page_pdfs)
            write_manifest(backup_dir, BackupManifest.UPDATED_PDFS, sorted(merged_pdfs))
        except Exception as exc:  # noqa: BLE001
            logging.exception("Conversion error: %s", exc)
            print_error(f"  ERR - PDF conversion failed: {exc}")
            return 1
    elif skip_convert:
        print("\n[2/3] PDF conversion skipped (enable with --with-pdf)")

    # ------------------------------------------------------------------
    # Stage 3: OCR + Markdown export
    # ------------------------------------------------------------------
    if pending is not None and not (pending.markdown.keys() - pending.pdf.keys()):
        return 0 if conversion_ok else 1

    print("\n[3/3] Exporting to Markdown...")

    # Build OCR engine
    from ..ai import get_provider as get_ai_provider
    from ..ocr import OCREngine
    from ..pdf_md_converter import MarkdownExporter

    ocr_engine: Optional[OCREngine] = None
    if use_ai_ocr and ai_provider:
        try:
            kwargs: dict = {}
            if ai_model:
                kwargs["model"] = ai_model
            if ai_api_key:
                kwargs["api_key"] = ai_api_key
            provider = get_ai_provider(ai_provider, **kwargs)
            if provider.is_available():
                ocr_engine = OCREngine(ai_provider=provider, use_ai=True)
                print(f"  AI OCR provider: {ai_provider} ({provider.model})")
            else:
                logging.error(
                    "AI provider '%s' is unavailable; check saved credentials and dependencies.",
                    ai_provider,
                )
                print_error(f"  ERR - AI provider '{ai_provider}' is unavailable. See the log.")
                return 1
        except (ValueError, ImportError) as exc:
            logging.exception("Could not initialise AI provider: %s", exc)
            return 1
    elif use_ai_ocr:
        print_warn("  WRN - AI OCR enabled but no --ai-provider given. OCR skipped.")

    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else ["reMarkable"]

    exporter = MarkdownExporter(
        output_dir=output_dir,
        backup_dir=backup_dir,
        ocr_engine=ocr_engine,
        tags=tag_list,
        embed_images=embed_images,
        inline_images=(
            config.get("inline_images", False) if inline_images is None else inline_images
        ),
        attachment_folder=config.get("attachment_folder", ""),
    )

    if pending is None:
        discovery = discover_notebooks()
        if discovery is None:
            return 1
        notebooks, inventory, live_uuids = discovery
        if notebook_filter and not notebooks:
            return 1

    # Filter to only notebooks that had PDFs generated in the pipeline
    export_callbacks = {}
    export_page_pdfs = converted_pages
    if pending is not None:
        notebooks = [
            nb
            for nb in notebooks
            if nb["uuid"] in pending.markdown and nb["uuid"] not in pending.pdf
        ]
        export_page_pdfs = {
            uuid: [backup_dir / "PagePDFs" / uuid / f"{page}.pdf" for page in entry["order"]]
            for uuid, entry in pending.markdown.items()
        }
        updated_pages = {uuid: set(entry["pages"]) for uuid, entry in pending.markdown.items()}
        export_callbacks = {"on_page_exported": pending.finish_page}
    elif not force_export and converted_pages is not None:
        converted_uuids = set(converted_pages.keys())
        notebooks = [n for n in notebooks if n["uuid"] in converted_uuids]
    elif not force_export and updated_uuids is not None and not skip_backup:
        notebooks = [n for n in notebooks if n["uuid"] in updated_uuids]

    exported, skipped, exported_dirs = 0, 0, []
    if not notebooks:
        print("  No notebooks to export — skipping")
    if notebooks or live_uuids is not None:
        exported, skipped, exported_dirs = exporter.export_all(
            notebooks=notebooks,
            inventory=inventory,
            live_uuids=live_uuids,
            pdf_output_dir=pdf_output_dir,
            force=force_export,
            converted_pages=export_page_pdfs,
            page_filter=page_filter,
            # A skipped backup supplies no change information for manual export.
            updated_pages=None if skip_backup and pending is None else updated_pages,
            **export_callbacks,
        )
    if notebooks:
        write_manifest(backup_dir, BackupManifest.UPDATED_MD, sorted(exported_dirs))
        if exporter.failed_pages:
            logging.error("Markdown export failed for %d page(s)", exporter.failed_pages)
            print_error(f"  ERR - Markdown export failed for {exporter.failed_pages} page(s).")
            return 1

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    elapsed = _time.monotonic() - _start_time
    mins, secs = divmod(int(elapsed), 60)

    print()
    print("=" * 70)
    print("  Sync Summary")
    print("=" * 70)
    if not skip_backup:
        print(f"  Backup     : {len(updated_uuids)} notebooks updated -> {backup_dir.absolute()}")
    else:
        print("  Backup     : skipped")
    if not skip_convert:
        print(
            f"  PDF        : {len(converted_pages or {})} notebooks converted -> {pdf_output_dir.absolute()}"
        )
    else:
        print("  PDF        : skipped")
    print(f"  Markdown   : {exported} exported, {skipped} unchanged -> {output_dir.absolute()}")
    print(f"  Duration   : {mins}m {secs}s")
    print("=" * 70)

    return 0 if conversion_ok else 1
