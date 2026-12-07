"""
Converter Module - Internal Helper

This is a helper module providing the conversion API.
Do not run directly - use RemarkableSync.py as the entry point.

Entry Point:
    RemarkableSync.py convert [OPTIONS]

This module provides:
- High-level conversion API with progress tracking
- Integration with hybrid_converter and template renderer
- Batch processing with error handling
"""

import logging
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .hybrid_converter import convert_notebook, find_notebooks, organize_notebooks_by_structure
from .template_renderer import TemplateRenderer
from .utils.console import create_progress, print_error
from .utils.output_paths import NotebookOutputPaths


def run_conversion(
    backup_dir: Path,
    output_dir: Path,
    verbose: str = "WRN",
    sample: Optional[int] = None,
    notebook_filter: Optional[str] = None,
    updated_uuids: Optional[set] = None,
    updated_pages: Optional[dict] = None,
    folder_filter: Optional[list] = None,
    on_notebook_converted: Optional[Callable[[str, List[Path], bool], None]] = None,
    rendered_pages: Optional[Dict[str, List[str]]] = None,
    on_page_rendered: Optional[Callable[[str, str], None]] = None,
    merge_baseline: Optional[Callable[[str, str], str]] = None,
) -> Tuple[bool, Dict[str, List[Path]], List[Path]]:
    """Run PDF conversion on backed up notebooks.

    Args:
        backup_dir: Directory containing ReMarkable backup files
        output_dir: Directory to save PDF files
        verbose: Enable verbose logging
        sample: Convert only first N notebooks
        notebook_filter: Convert only this notebook (by UUID or name)
        updated_uuids: Set of notebook UUIDs to convert. When None, all are converted.
        updated_pages: Dict mapping notebook UUID to set of changed page IDs
        folder_filter: List of top-level folder names to include.
        on_notebook_converted: Checkpoint a merged notebook with its ordered pages and change flag.
        rendered_pages: Mapping of notebook UUIDs to page IDs already rendered for this update.
        on_page_rendered: Checkpoint a newly rendered page by notebook UUID and page ID.
        merge_baseline: Preserve the pre-merge digest across retries for a pending notebook.

    Returns:
        Tuple of (success, converted, merged_pdfs). ``success`` is True
        when conversion finishes without errors, including when there is
        no work. ``converted`` maps changed notebook UUIDs to their
        per-page PDF paths, and ``merged_pdfs`` lists merged notebook PDF paths.
    """
    if not backup_dir.is_dir():
        logging.error("Backup path is not a directory: %s", backup_dir)
        return False, {}, []

    output_dir.mkdir(parents=True, exist_ok=True)

    if updated_uuids is not None:
        logging.info(f"Converting only {len(updated_uuids)} updated notebooks")

    # Find notebooks
    all_items = find_notebooks(backup_dir)

    # A failed directory scan cannot establish that there is no work.
    if getattr(all_items, "scan_failed", False):
        return False, {}, []

    if not all_items:
        logging.info("No items found in backup directory — skipping conversion")
        return True, {}, []

    # Keep the entire inventory for output naming, including unselected notebooks.
    organization = organize_notebooks_by_structure(all_items, backup_dir)
    inventory = organization["documents_to_convert"]
    notebooks = inventory
    paths = NotebookOutputPaths(
        backup_dir,
        output_dir,
        inventory,
        pdf=True,
        live_uuids=getattr(all_items, "live_uuids", None),
    )

    if updated_uuids is not None:
        if not updated_uuids:
            logging.info("No updated notebooks — skipping conversion")
            print("  No notebooks changed — skipping conversion")
            paths.save(())
            return True, {}, []
        notebooks = [item for item in notebooks if item["uuid"] in updated_uuids]
        if not notebooks:
            logging.info("No updated notebooks found for conversion")
            paths.save(())
            return True, {}, []

    if notebook_filter:
        notebooks = [
            item
            for item in notebooks
            if item["uuid"] == notebook_filter or item["name"] == notebook_filter
        ]
        if not notebooks:
            paths.save(())
            logging.error(f"Notebook not found: {notebook_filter}")
            return False, {}, []

    # Filter by selected folders if provided
    if folder_filter:
        include_root = "(Root)" in folder_filter
        real_folders = {f for f in folder_filter if f != "(Root)"}

        def _in_selected_folders(nb):
            fp = nb.get("folder_path", "")
            if not fp:
                return include_root  # Root-level notebooks
            top_folder = fp.split("/")[0]
            return top_folder in real_folders

        before = len(notebooks)
        notebooks = [nb for nb in notebooks if _in_selected_folders(nb)]
        logging.info(
            f"Folder filter applied: {len(notebooks)}/{before} notebooks in selected folders"
        )

    if not notebooks:
        paths.save(())
        logging.info("No convertible notebooks found — skipping conversion")
        return True, {}, []

    # Apply sample limit if specified
    if sample and sample > 0:
        notebooks = notebooks[:sample]

    paths.save(nb["uuid"] for nb in notebooks)

    # Initialize template renderer if templates directory exists
    templates_dir = backup_dir / "Templates"
    template_renderer = None
    if templates_dir.exists():
        try:
            template_renderer = TemplateRenderer(templates_dir)
            logging.info(
                f"Template rendering enabled ({len(template_renderer.templates_metadata)} templates loaded)"
            )
        except Exception as e:
            logging.warning(f"Failed to initialize template renderer: {e}")

    # Convert notebooks with per-page Rich progress bar
    successful = 0
    failed = 0
    converted: Dict[str, List[Path]] = {}
    merged_pdfs: List[Path] = []

    # Count total pages across all notebooks for the progress bar
    total_pages = 0
    for nb in notebooks:
        total_pages += len(nb.get("v5_files", []))
        total_pages += len(nb.get("v6_files", []))
        total_pages += len(nb.get("v4_files", []))
        total_pages += len(nb.get("pdf_files", []))

    print(f"  Converting {len(notebooks)} notebooks ({total_pages} pages)...")

    with create_progress("Converting") as progress:
        task = progress.add_task("Converting", total=total_pages)
        overall_page_counter = [0]

        for notebook in notebooks:
            nb_name = notebook["name"][:30]
            nb_total = (
                len(notebook.get("v5_files", []))
                + len(notebook.get("v6_files", []))
                + len(notebook.get("v4_files", []))
                + len(notebook.get("pdf_files", []))
            )
            page_counter = [0]  # mutable so the lambda can update it

            def _on_page_done(
                _pc=page_counter,
                _overall=overall_page_counter,
                _nb=nb_name,
                _nbt=nb_total,
                cached=False,
            ):
                _pc[0] += 1
                _overall[0] += 1
                progress.update(task, advance=1)
                suffix = " [cached]" if cached else ""
                logging.info(
                    "PDF: %s (page %d/%d, overall %d/%d)%s",
                    _nb,
                    _pc[0],
                    _nbt,
                    _overall[0],
                    total_pages,
                    suffix,
                )

            def _on_page_start(_pc=page_counter, _nb=nb_name, _nbt=nb_total):
                progress.update(
                    task,
                    description=f"{_nb} (page {_pc[0] + 1} of {_nbt})",
                )

            progress.update(task, description=f"{nb_name} (page 1 of {nb_total})")

            uuid = notebook["uuid"]

            def _page_rendered(page_id, notebook_uuid=uuid):
                on_page_rendered(notebook_uuid, page_id)

            render_callbacks = {}
            if on_page_rendered is not None:
                render_callbacks = {
                    "rendered_page_ids": set((rendered_pages or {}).get(uuid, [])),
                    "on_page_rendered": _page_rendered,
                }
            if merge_baseline is not None:

                def _merge_baseline(digest, notebook_uuid=uuid):
                    return merge_baseline(notebook_uuid, digest)

                render_callbacks["merge_baseline"] = _merge_baseline
            try:
                notebook_changed_pages = None
                if updated_pages is not None:
                    notebook_changed_pages = updated_pages.get(notebook["uuid"], set())

                results = convert_notebook(
                    notebook,
                    output_dir,
                    backup_dir,
                    template_renderer,
                    changed_page_ids=notebook_changed_pages,
                    on_page_done=_on_page_done,
                    on_page_start=_on_page_start,
                    output_stem=paths[notebook["uuid"]],
                    **render_callbacks,
                )

                pdf_outputs = [
                    path
                    for path in results["output_files"]
                    if isinstance(path, Path) and path.suffix.lower() == ".pdf"
                ]
                if results.get("failed_pages") or not pdf_outputs:
                    failed += 1
                    logging.error("PDF conversion failed for notebook %s", notebook["name"])
                else:
                    successful += 1
                    page_pdfs = results.get("page_pdfs", [])
                    merged = pdf_outputs
                    merged_pdfs.extend(merged)
                    if page_pdfs and results.get("pdf_changed", True):
                        converted[notebook["uuid"]] = page_pdfs
                    elif page_pdfs:
                        logging.debug(
                            "PDF unchanged after conversion, skipping MD: %s", notebook["name"]
                        )
            except Exception as e:
                failed += 1
                logging.exception("PDF conversion failed for notebook %s", notebook["name"])
                print_error(f"  ERR - Failed to convert {notebook['name']}: {e}")
                continue
            if (
                on_notebook_converted is not None
                and not results.get("failed_pages")
                and pdf_outputs
            ):
                on_notebook_converted(uuid, page_pdfs, results.get("pdf_changed", True))

    print(f"  Conversion complete: {successful}/{len(notebooks)} notebooks converted")
    return successful > 0 and failed == 0, converted, merged_pdfs
