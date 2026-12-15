"""Render Markdown attachments from the same PDF page seen by OCR."""

import json
import logging
import re
import tempfile
from pathlib import Path
from urllib.parse import quote

from .ocr.ocr_engine import FIGURE_MARKER
from .utils import sanitize_name


def _obsidian_folder(directory: Path) -> str:
    """Only Obsidian's './folder' mode places attachments beneath each note."""
    for parent in (directory, *directory.parents):
        settings = parent / ".obsidian" / "app.json"
        try:
            data = json.loads(settings.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            logging.warning("Could not read Obsidian settings at %s", settings)
            break
        folder = data.get("attachmentFolderPath") if isinstance(data, dict) else None
        if isinstance(folder, str) and folder.startswith("./"):
            return folder[2:]
        break
    return ""


def resolve_attachment_folder(output_dir: Path, configured: str, inline: bool) -> Path:
    folder = configured or (_obsidian_folder(output_dir.resolve()) if inline else "")
    if (
        isinstance(folder, str)
        and folder
        and all(
            part and part == sanitize_name(part) and not part.endswith(".") and part.isprintable()
            for part in folder.split("/")
        )
    ):
        return Path(folder)
    if folder:
        logging.warning("Ignoring unsafe attachment folder")
    return Path("_images")


def _boxes(text: str) -> list[tuple[int, int, int, int]]:
    """Reject the entire set if a figure might be lost. Bound work from model output."""
    markers = FIGURE_MARKER.findall(text)
    if len(markers) > 32:
        return []
    boxes = []
    for marker in markers:
        if not re.fullmatch(r"\s*[0-9]{1,4}(\s*,\s*[0-9]{1,4}){3}\s*", marker):
            return []
        left, top, right, bottom = map(int, marker.split(","))
        if not (left < right <= 1000 and top < bottom <= 1000):
            return []
        boxes.append((left, top, right, bottom))
    return boxes


def _save_png(path: Path, data: bytes) -> None:
    """Replace atomically, without writing through an existing symlink."""
    staged = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(staged.name)
    try:
        with staged:
            staged.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def embed_page_images(
    pdf: Path, directory: Path, folder: Path, page_id: str, page_num: int, text: str, inline: bool
) -> tuple[str, str]:
    """Insert crops in reading order, falling back to a full-page attachment."""
    import fitz

    target = directory / folder
    if not target.resolve().is_relative_to(directory.resolve()):
        raise OSError("Attachment folder escapes notebook directory")
    target.mkdir(parents=True, exist_ok=True)

    with fitz.open(str(pdf)) as doc:
        boxes = _boxes(text) if inline and len(doc) == 1 else []
        if boxes:
            page = doc[0]
            width, height = page.rect.width / 1000, page.rect.height / 1000
            links = []
            for index, (left, top, right, bottom) in enumerate(boxes, start=1):
                clip = fitz.Rect(left * width, top * height, right * width, bottom * height)
                name = f"figure_{page_id}_{index:03d}.png"
                _save_png(target / name, page.get_pixmap(dpi=150, clip=clip).tobytes("png"))
                links.append(f"![figure {index}]({quote((folder / name).as_posix())})")
            replacements = iter(links)
            return FIGURE_MARKER.sub(lambda _: "\n\n" + next(replacements) + "\n\n", text), ""

        if inline:
            text = FIGURE_MARKER.sub("", text)
        # Legacy merged-PDF exports have a single attachment for the last page.
        # In inline mode retain every page when there is no per-page cache.
        if inline and len(doc) > 1:
            links = []
            for number, page in enumerate(doc, start=1):
                name = f"page_{number:03d}.png"
                _save_png(target / name, page.get_pixmap(dpi=150).tobytes("png"))
                links.append(f"![page {number}]({quote((folder / name).as_posix())})")
            return text, "\n\n".join(links)
        name = f"page_{page_id}.png"
        _save_png(target / name, doc[-1].get_pixmap(dpi=150).tobytes("png"))
        return text, f"![page {page_num}]({quote((folder / name).as_posix())})"
