"""Markdown exporter for RemarkableSync.

Converts backed-up ReMarkable notebooks into Markdown files, optionally
enriched with AI-transcribed handwriting text and embedded page-image
attachments.

Output structure (inside the output directory)::

    <output_dir>/
        <folder_path>/
            <notebook_name>.md          ← Markdown note
            <notebook_name>/
                page_<page_id>.png      ← page images (attachments)
                page_002.png
                ...
"""

import hashlib
import json
import logging
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import yaml

from .ocr.ocr_engine import OCREngine
from .utils import sanitize_name
from .utils.name_registry import NameRegistry
from .utils.output_paths import NotebookOutputPaths, notebook_output_stem

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _FrontmatterDumper(yaml.SafeDumper):
    def represent_str(self, value: str) -> yaml.ScalarNode:
        # Escape Unicode line separators to keep them inside the scalar.
        # In particular, YAML folds a literal NEL into a space.
        if any(separator in value for separator in "\x85\u2028\u2029"):
            return self.represent_scalar("tag:yaml.org,2002:str", value, style='"')
        return super().represent_str(value)


_FrontmatterDumper.add_representer(str, _FrontmatterDumper.represent_str)


def _file_hash(path: Path) -> str:
    """Return the MD5 hex-digest of *path*."""
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Markdown exporter
# ---------------------------------------------------------------------------


@dataclass
class _OCRState:
    rate_limited: bool = False


class MarkdownExporter:
    """Export ReMarkable notebooks as Markdown notes."""

    def __init__(
        self,
        output_dir: Path,
        backup_dir: Path,
        ocr_engine: Optional[OCREngine] = None,
        tags: Optional[List[str]] = None,
        embed_images: bool = True,
        registry: Optional[NameRegistry] = None,
    ):
        self.output_dir = output_dir
        self.backup_dir = backup_dir
        self.ocr_engine = ocr_engine
        self.tags = tags or ["remarkable"]
        self.embed_images = embed_images
        self.registry = registry
        self.failed_pages = 0

        self.output_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _get_content_page_order(notebook: Dict) -> Optional[List[str]]:
        """Return ordered page IDs from the notebook's .content file."""
        metadata_file = notebook.get("metadata_file")
        if not metadata_file:
            return None
        content_path = metadata_file.with_suffix(".content")
        if not content_path.exists():
            return None
        try:
            with open(content_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            page_ids = data.get("pages", [])
            if not page_ids:
                cpages = data.get("cPages", {}).get("pages", [])
                page_ids = [p["id"] for p in cpages if "id" in p]
            return page_ids if page_ids else None
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Page image export
    # ------------------------------------------------------------------

    def _export_page_images(
        self,
        pdf_path: Path,
        images_dir: Path,
    ) -> List[Path]:
        """Rasterise PDF pages and copy them into *images_dir/_images/*.

        Returns a list of paths suitable for embedded image links.
        """
        if not self.embed_images:
            return []
        if not pdf_path.exists():
            return []

        target_dir = images_dir / "_images"
        target_dir.mkdir(parents=True, exist_ok=True)

        try:
            from pdf2image import convert_from_path  # type: ignore

            pages = convert_from_path(str(pdf_path), dpi=150)
            image_paths: List[Path] = []
            for idx, page in enumerate(pages, start=1):
                dest = target_dir / f"page_{idx:03d}.png"
                page.save(str(dest), "PNG")
                image_paths.append(dest)
            return image_paths
        except ImportError:
            logging.debug("pdf2image not available – skipping page image export")
        except Exception as exc:  # noqa: BLE001
            logging.warning("Failed to export page images from %s: %s", pdf_path.name, exc)

        return []

    # ------------------------------------------------------------------
    # Markdown building
    # ------------------------------------------------------------------

    @staticmethod
    def _notebook_created_date(notebook: Dict) -> Optional[date]:
        """Read the notebook's UTC date from the tablet's millisecond timestamps."""
        for key in ("createdTime", "lastModified"):
            value = notebook.get(key)
            if type(value) not in (str, int):
                continue
            try:
                return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).date()
            except (ValueError, OverflowError, OSError):
                continue
        return None

    def _build_page_markdown(
        self,
        title: str,
        notebook_name: str,
        notebook_uuid: str,
        folder_path: str,
        page_num: int,
        page_text: str,
        page_image: Optional[Path] = None,
        page_id: Optional[str] = None,
        created: Optional[date] = None,
    ) -> str:
        """Build Markdown content for a single page."""
        lines: List[str] = []

        # Determine AI provider/model from OCR engine
        ai_provider = ""
        ai_model = ""
        if self.ocr_engine and self.ocr_engine.ai_provider:
            provider = self.ocr_engine.ai_provider
            ai_model = getattr(provider, "model", "")
            ai_provider = type(provider).__name__

        props = {
            "title": title,
            "source": "reMarkable",
            "remarkable_id": notebook_uuid,
            "notebook": notebook_name,
            "folder": folder_path or "/",
            "page": page_num,
        }
        if created is not None:
            props["created"] = created
        if page_id:
            props["remarkable_page_id"] = page_id
        if ai_provider:
            props["ai_provider"] = ai_provider
        if ai_model:
            props["ai_model"] = str(ai_model)
        props["tags"] = self.tags
        frontmatter = yaml.dump(
            props, Dumper=_FrontmatterDumper, sort_keys=False, allow_unicode=True
        )
        lines.append(f"---\n{frontmatter}---\n\n")

        if page_text.strip():
            # Strip leading H1 if it matches the title (already in frontmatter)
            body = page_text.strip()
            first_line = body.split("\n", 1)[0].strip()
            if first_line.startswith("# ") and first_line[2:].strip().upper() == title.upper():
                body = body.split("\n", 1)[1].strip() if "\n" in body else ""
            if body:
                lines.append(body)
                lines.append("\n\n")

        if page_image and page_image.exists():
            link = f"_images/{page_image.name}"
            lines.append(f"![page {page_num}]({link})\n")

        return "".join(lines)

    @staticmethod
    def _extract_title(text: str, page_num: int) -> str:
        """Extract a title and optional date from OCR text.

        Returns format: ``YYYY-MM-DD - Title``, ``YYYY-MM-DD - Page N``,
        or ``Page N`` depending on what's found.
        """
        import re

        title = ""
        date_str = ""

        if text and text.strip():
            # Look for dates in common formats
            # Matches: 8/27/24, 08/27/2024, 2024-08-27, Aug 27, 2024, etc.
            date_patterns = [
                # YYYY-MM-DD
                (
                    r"(\d{4})-(\d{1,2})-(\d{1,2})",
                    lambda m: f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}",
                ),
                # M/D/YY or MM/DD/YY
                (
                    r"(\d{1,2})/(\d{1,2})/(\d{2})(?!\d)",
                    lambda m: f"20{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}",
                ),
                # M/D/YYYY or MM/DD/YYYY
                (
                    r"(\d{1,2})/(\d{1,2})/(\d{4})",
                    lambda m: f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}",
                ),
            ]
            for pattern, formatter in date_patterns:
                match = re.search(pattern, text)
                if match:
                    try:
                        date_str = formatter(match)
                    except (ValueError, IndexError):
                        pass
                    break

            # Look for title: first heading or first short non-empty line
            for line in text.strip().split("\n"):
                line = line.strip()
                if not line:
                    continue
                # Skip lines that are just dates
                if re.match(r"^[_*]*\d{1,2}/\d{1,2}/\d{2,4}[_*]*$", line):
                    continue
                if re.match(r"^[_*]*\d{4}-\d{1,2}-\d{1,2}[_*]*$", line):
                    continue
                if line.startswith("#"):
                    candidate = line.lstrip("#").strip()
                    if candidate:
                        title = candidate
                        break
                elif len(line) < 80:
                    title = line
                    break

        # Build final title
        if date_str and title:
            return f"{date_str} - {title}"
        elif date_str:
            return date_str
        elif title:
            return title
        else:
            return ""

    # ------------------------------------------------------------------
    # Export entry point
    # ------------------------------------------------------------------

    @staticmethod
    def _index_page_notes(
        notebook_dir: Path, notebook_id: str
    ) -> Tuple[Dict[str, Dict[Path, Tuple[int, bool]]], set[int]]:
        """Group generated notes by page ID and legacy notes by page number."""
        by_id = {}
        legacy_positions = set()
        for path in notebook_dir.glob("*.md"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                with path.open(encoding="utf-8") as note:
                    if note.readline().rstrip() != "---":
                        continue
                    frontmatter = []
                    for line in note:
                        if line.rstrip("\r\n") == "---":
                            break
                        frontmatter.append(line)
                    else:
                        continue
                try:
                    fields = yaml.safe_load("".join(frontmatter))
                except (yaml.YAMLError, ValueError):
                    fields = None
                if (
                    not isinstance(fields, dict)
                    or not isinstance(fields.get("remarkable_id"), str)
                    or not isinstance(fields.get("remarkable_page_id", ""), str)
                ):
                    # Older exports may have invalid YAML or IDs that YAML reads as numbers.
                    fields = dict(
                        line.rstrip().split(": ", 1) for line in frontmatter if ": " in line
                    )
                    fields["title"] = fields.get("title", "").removeprefix('"').removesuffix('"')
                page_num = int(fields.get("page", ""))
            except (OSError, OverflowError, TypeError, ValueError):
                continue
            if fields.get("source") != "reMarkable" or fields.get("remarkable_id") != notebook_id:
                continue
            prefix = f"{page_num:03d}"
            if path.stem != prefix and not path.stem.startswith(f"{prefix} - "):
                continue
            page_id = fields.get("remarkable_page_id")
            if isinstance(page_id, str) and page_id:
                raw_title = fields.get("title")
                title = sanitize_name(raw_title) if isinstance(raw_title, str) else ""
                expected_stem = f"{prefix} - {title}" if title else prefix
                matches_stem = path.stem == expected_stem or (
                    title == f"Page {page_num}" and path.stem == prefix
                )
                by_id.setdefault(page_id, {})[path] = (page_num, matches_stem)
            else:
                legacy_positions.add(page_num)
        return by_id, legacy_positions

    @staticmethod
    def _write_page_note(
        notebook_dir: Path, stem: str, content: bytes, prior_paths: set[Path]
    ) -> None:
        path = notebook_dir / f"{stem}.md"
        collision_stem = stem if " - " in stem else f"{stem} - Page"
        suffix = 1
        # Another page can still occupy this name during a reorder.
        while path not in prior_paths and (path.exists() or path.is_symlink()):
            path = notebook_dir / f"{collision_stem} ({suffix}).md"
            suffix += 1

        # Stage beside the destination so atomic replacement works on any vault volume.
        # A hidden, non-Markdown file keeps incomplete writes out of the note list.
        replacement = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=notebook_dir, prefix=".rs-md-", suffix=".tmp", delete=False
            ) as staged:
                replacement = Path(staged.name)
                staged.write(content)
            replacement.replace(path)
        finally:
            if replacement is not None:
                replacement.unlink(missing_ok=True)

        for old_path in prior_paths - {path}:
            old_path.unlink(missing_ok=True)

    def _move_page_note(self, source: Path, page_num: int) -> None:
        """Move a generated note to its new position without changing its body."""
        lines = source.read_bytes().splitlines(keepends=True)
        for index, line in enumerate(lines[1:], start=1):
            if line.rstrip() == b"---":
                break
            if line.startswith(b"page: "):
                ending = line[len(line.rstrip(b"\r\n")) :]
                lines[index] = f"page: {page_num}".encode() + ending
                _, separator, title = source.stem.partition(" - ")
                stem = f"{page_num:03d}{separator}{title}"
                self._write_page_note(source.parent, stem, b"".join(lines), {source})
                return

        raise OSError(f"Missing page metadata in {source}")

    def export_notebook(
        self,
        notebook: Dict,
        pdf_path: Path,
        force: bool = False,
        page_pdfs: Optional[List[Path]] = None,
        on_page_done: Optional[callable] = None,
        changed_page_ids: Optional[set] = None,
        page_filter: Optional[int] = None,
        on_page_exported: Optional[Callable[[str], None]] = None,
        output_stem: Optional[Path] = None,
        *,
        _ocr_state: Optional[_OCRState] = None,
    ) -> Optional[Path]:
        """Export a notebook as a folder with one Markdown file per page.

        Args:
            notebook: Notebook metadata dict.
            pdf_path: Path to the converted PDF for this notebook.
            force: Re-export even if the notebook hasn't changed.
            page_pdfs: Optional list of cached per-page PDF paths.
            on_page_done: Callback ``(page_num, total_pages, cached=False)``
                called after each page is processed. *cached* is True when
                an unchanged page is skipped or its exported note is moved.
            changed_page_ids: Set of page IDs (UUID stems) known to have
                changed in the backup.  When provided, pages in this set
                are always re-exported regardless of hash state.
            page_filter: One-based page number to export from a per-page PDF list.
            output_stem: Preallocated notebook directory relative to the output root.
            _ocr_state: OCR state shared by notebooks in one batch export.

        Returns:
            Path to the notebook folder, or *None* on failure.
        """
        uuid = notebook["uuid"]
        name = notebook["name"]
        folder_path = notebook.get("folder_path", "")
        created = self._notebook_created_date(notebook)

        if output_stem is None:
            output_stem = notebook_output_stem(notebook, pdf=False)
        notebook_dir = self.output_dir / output_stem
        notebook_dir.mkdir(parents=True, exist_ok=True)

        # Determine pages to process
        pages_to_process = []
        if page_pdfs:
            pages_to_process = [
                (number, path, path.stem)
                for number, path in enumerate(page_pdfs, start=1)
                if on_page_exported is not None or path.exists()
            ]
            if page_filter:
                if 1 <= page_filter <= len(page_pdfs):
                    pages_to_process = [page for page in pages_to_process if page[0] == page_filter]
                else:
                    logging.warning(
                        "Page %d not found (notebook has %d pages)", page_filter, len(page_pdfs)
                    )
        elif pdf_path.exists():
            pages_to_process = [(1, pdf_path, None)]

        if not pages_to_process:
            logging.warning("No PDFs found for notebook '%s'", name)
            self.failed_pages += 1
            return None

        total_pages = len(page_pdfs) if page_pdfs else len(pages_to_process)
        notes_by_id, legacy_positions = self._index_page_notes(notebook_dir, uuid)
        failed_before = self.failed_pages
        ocr_state = _ocr_state if _ocr_state is not None else _OCRState()

        with tempfile.TemporaryDirectory(prefix="rs_md_") as tmp_str:
            tmp_dir = Path(tmp_str)

            for pg_idx, pg_pdf, page_id in pages_to_process:
                existing_notes = notes_by_id.get(page_id, {}) if page_id else {}
                if (
                    not force
                    and changed_page_ids is not None
                    and pg_pdf.stem not in changed_page_ids
                    and (
                        on_page_exported is not None or existing_notes or pg_idx in legacy_positions
                    )
                ):
                    source = min(
                        existing_notes,
                        key=lambda path: (
                            existing_notes[path][0] != pg_idx,
                            not existing_notes[path][1],
                            path,
                        ),
                        default=None,
                    )
                    if source is not None and existing_notes[source][0] != pg_idx:
                        try:
                            self._move_page_note(source, pg_idx)
                        except OSError as exc:
                            logging.error("Failed to move page %d of '%s': %s", pg_idx, name, exc)
                            self.failed_pages += 1
                    if on_page_done:
                        on_page_done(pg_idx, total_pages, cached=True)
                    continue

                if on_page_exported is not None and not pg_pdf.exists():
                    logging.error("Missing PDF for '%s' page %d", name, pg_idx)
                    self.failed_pages += 1
                    continue

                # Rasterise page to image
                page_image: Optional[Path] = None
                page_images: List[Path] = []  # noqa: F841

                if self.embed_images:
                    images_dir = notebook_dir / "_images"
                    images_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        import fitz  # PyMuPDF

                        doc = fitz.open(str(pg_pdf))
                        for fitz_page in doc:
                            pix = fitz_page.get_pixmap(dpi=150)
                            image_id = page_id or f"{pg_idx:03d}"
                            dest = images_dir / f"page_{image_id}.png"
                            pix.save(str(dest))
                            page_image = dest
                        doc.close()
                    except ImportError:
                        pass
                    except Exception as exc:
                        logging.warning("Image export failed for page %d: %s", pg_idx, exc)

                # OCR this page
                page_text = ""
                ocr_failed = ocr_state.rate_limited
                if self.ocr_engine and not ocr_state.rate_limited:
                    from src.ai.base_provider import AIProviderError, AIRateLimitError
                    from src.utils.console import print_error, print_warn

                    raster_images = self.ocr_engine.pdf_to_images(
                        pg_pdf, tmp_dir / f"ocr_page_{pg_idx:03d}"
                    )
                    if not raster_images:
                        logging.error("Could not rasterise '%s' page %d for OCR", name, pg_idx)
                        ocr_failed = True
                    if raster_images and self.ocr_engine.use_ai and self.ocr_engine.ai_provider:
                        try:
                            raw = self.ocr_engine.ai_provider.transcribe_handwriting(
                                raster_images, context=f"{name} (page {pg_idx})"
                            )
                            if raw:
                                page_text = self.ocr_engine.ai_provider.cleanup_text(
                                    raw, context=f"{name} (page {pg_idx})"
                                )
                        except AIRateLimitError as exc:
                            wait_min = (exc.retry_after + 59) // 60
                            logging.warning("Rate limited for '%s' page %d: %s", name, pg_idx, exc)
                            print_warn(
                                f"  WRN - Rate limited — retry in ~{wait_min} min. "
                                f"Skipping OCR for remaining pages."
                            )
                            ocr_state.rate_limited = True
                            ocr_failed = True
                        except AIProviderError as exc:
                            logging.error("OCR failed for '%s' page %d: %s", name, pg_idx, exc)
                            print_error(f"  ERR - OCR failed for '{name}' page {pg_idx}")
                            ocr_failed = True

                if ocr_failed:
                    self.failed_pages += 1
                    if on_page_done:
                        on_page_done(pg_idx, total_pages)
                    continue

                # Derive title from OCR text
                title = self._extract_title(page_text, pg_idx)
                safe_title = sanitize_name(title)

                # Build and write per-page Markdown
                md_content = self._build_page_markdown(
                    title=title or f"Page {pg_idx}",
                    notebook_name=name,
                    notebook_uuid=uuid,
                    folder_path=folder_path,
                    page_num=pg_idx,
                    page_text=page_text,
                    page_image=page_image,
                    page_id=page_id,
                    created=created,
                )

                stem = f"{pg_idx:03d}"
                if safe_title:
                    stem += f" - {safe_title}"
                try:
                    self._write_page_note(
                        notebook_dir, stem, md_content.encode(), set(existing_notes)
                    )
                except OSError as exc:
                    logging.error("Failed to write page %d of '%s': %s", pg_idx, name, exc)
                    self.failed_pages += 1
                else:
                    if on_page_exported is not None:
                        on_page_exported(pg_pdf.stem)

                if on_page_done:
                    on_page_done(pg_idx, total_pages)

        if self.failed_pages != failed_before:
            logging.error("Markdown export incomplete for notebook %s", name)
            return None
        logging.info("Exported notebook: %s (%d pages)", name, total_pages)
        return notebook_dir

    def export_all(
        self,
        notebooks: List[Dict],
        pdf_output_dir: Path,
        force: bool = False,
        converted_pages: Optional[Dict[str, List[Path]]] = None,
        page_filter: Optional[int] = None,
        updated_pages: Optional[Dict[str, set]] = None,
        on_page_exported: Optional[Callable[[str, str], None]] = None,
        inventory: Optional[List[Dict]] = None,
        live_uuids: Optional[set[str]] = None,
    ) -> Tuple[int, int, List[Path]]:
        """Export all notebooks to Markdown.

        Args:
            notebooks: List of notebook metadata dicts.
            pdf_output_dir: Directory containing the converted PDFs (mirrors
                the folder hierarchy).
            force: Re-export all notebooks regardless of change status.
            converted_pages: Dict mapping notebook UUID to list of per-page
                PDF paths produced by the PDF conversion step.  When provided,
                these are used directly instead of scanning the cache dir.
            updated_pages: Dict mapping notebook UUID to set of changed page
                IDs from the backup stage.
            inventory: All discovered documents, including those filtered out of this export.
            live_uuids: All document IDs from a complete backup inventory, when available.

        Returns:
            ``(exported_count, skipped_count, exported_dirs)`` tuple where
            *exported_dirs* lists the notebook output directories that were written.
        """
        from .utils.console import create_progress

        exported = 0
        skipped = 0
        exported_dirs: List[Path] = []
        doc_notebooks = [nb for nb in notebooks if nb.get("type") == "DocumentType"]
        all_documents = doc_notebooks if inventory is None else inventory
        note_paths = NotebookOutputPaths(
            self.backup_dir, self.output_dir, all_documents, pdf=False, live_uuids=live_uuids
        )
        note_paths.save(nb["uuid"] for nb in doc_notebooks)
        if not doc_notebooks:
            return exported, skipped, exported_dirs
        pdf_paths = NotebookOutputPaths(self.backup_dir, pdf_output_dir, all_documents, pdf=True)

        # Count total pages for progress bar
        total_pages = 0
        nb_page_counts = []
        # Count total pages that actually need OCR processing
        total_ocr_pages = 0
        for nb in doc_notebooks:
            count = 0
            if converted_pages and nb["uuid"] in converted_pages:
                count = len(converted_pages[nb["uuid"]])
            else:
                cache = self.backup_dir / "PagePDFs" / nb["uuid"]
                if cache.exists():
                    count = len([p for p in cache.glob("*.pdf") if not p.stem.endswith("_content")])
            count = max(count, 1)
            nb_page_counts.append(count)
            total_pages += count

            # Count only pages that will actually be processed
            nb_changed = None
            if not force and updated_pages is not None:
                nb_changed = updated_pages.get(nb["uuid"], set())
            if nb_changed is not None and converted_pages and nb["uuid"] in converted_pages:
                total_ocr_pages += sum(
                    1 for p in converted_pages[nb["uuid"]] if p.stem in nb_changed
                )
            else:
                total_ocr_pages += count

        ocr_counter = [0]
        ocr_state = _OCRState()

        with create_progress("Exporting") as progress:
            task = progress.add_task("Exporting", total=total_pages)

            for i, notebook in enumerate(doc_notebooks):
                nb_name = notebook["name"][:30]
                nb_pages = nb_page_counts[i]
                progress.update(
                    task,
                    description=f"{nb_name} (page 1 of {nb_pages})",
                )

                pdf_stem = pdf_paths[notebook["uuid"]]
                pdf_path = pdf_output_dir / pdf_stem.with_name(f"{pdf_stem.name}.pdf")

                # Use page PDFs from pipeline if available, else scan cache
                page_pdfs_list: Optional[List[Path]] = None
                if converted_pages and notebook["uuid"] in converted_pages:
                    page_pdfs_list = converted_pages[notebook["uuid"]]
                else:
                    page_cache_dir = self.backup_dir / "PagePDFs" / notebook["uuid"]
                    if page_cache_dir.exists():
                        pdfs_on_disk = {
                            p.stem: p
                            for p in page_cache_dir.glob("*.pdf")
                            if not p.stem.endswith("_content")
                        }
                        if pdfs_on_disk:
                            # Order by .content file if available
                            ordered = self._get_content_page_order(notebook)
                            if ordered:
                                page_pdfs_list = [
                                    pdfs_on_disk[pid] for pid in ordered if pid in pdfs_on_disk
                                ]
                            else:
                                page_pdfs_list = sorted(pdfs_on_disk.values())

                def _on_page(
                    pg_num,
                    pg_total,
                    _nb_name=nb_name,
                    _oc=ocr_counter,
                    _total_ocr=total_ocr_pages,
                    cached=False,
                ):
                    if cached:
                        logging.info("MD: %s (page %d/%d) [cached]", _nb_name, pg_num, pg_total)
                    else:
                        _oc[0] += 1
                        counter = str(_oc[0])
                        if _oc[0] <= _total_ocr:
                            counter += f" of {_total_ocr}"
                        desc = f"OCR page {counter} ({_nb_name} page {pg_num})"
                        progress.update(task, advance=1, description=desc)
                        logging.info("MD: %s", desc)

                nb_changed_pages = None
                if updated_pages is not None:
                    nb_changed_pages = updated_pages.get(notebook["uuid"], set())

                def _page_exported(page_id, uuid=notebook["uuid"]):
                    on_page_exported(uuid, page_id)

                result = self.export_notebook(
                    notebook,
                    pdf_path,
                    force=force,
                    page_pdfs=page_pdfs_list,
                    on_page_done=_on_page,
                    changed_page_ids=nb_changed_pages,
                    page_filter=page_filter,
                    on_page_exported=_page_exported if on_page_exported is not None else None,
                    output_stem=note_paths[notebook["uuid"]],
                    _ocr_state=ocr_state,
                )
                # Ensure we advance the full count even if pages were fewer
                remaining = nb_pages - (nb_pages if result else 0)
                if remaining > 0:
                    progress.update(task, advance=remaining)

                if result:
                    exported += 1
                    exported_dirs.append(result)
                else:
                    skipped += 1

        logging.info("Markdown export complete: %d exported, %d skipped", exported, skipped)
        return exported, skipped, exported_dirs
