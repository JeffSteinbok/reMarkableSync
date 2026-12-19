"""OCR engine for extracting text from ReMarkable notebook PDFs.

Strategy
--------
1. Convert PDF pages to PNG images using PyMuPDF (preferred) or pdf2image/Poppler.
2. Send the images to a configured AI provider for vision-based handwriting
   transcription.

External dependencies (all optional – graceful degradation if missing):
- ``PyMuPDF`` (``pip install pymupdf``) – recommended, no system deps
- ``pdf2image``  + Poppler system package (legacy fallback)
"""

import logging
import re
from pathlib import Path
from typing import List, Optional

from ..ai.base_provider import BaseAIProvider

FIGURE_MARKER = re.compile(r"\[\[rm-figure:([^\]\r\n]*)\]\]")


class OCREngine:
    """Extract text from notebook PDF files using AI vision."""

    def __init__(
        self,
        ai_provider: Optional[BaseAIProvider] = None,
        use_ai: bool = True,
        image_dpi: int = 300,
    ):
        """Initialise the OCR engine.

        Args:
            ai_provider: Configured AI provider instance.
            use_ai: When *False* skip AI even if a provider is configured.
            image_dpi: Resolution used when rasterising PDF pages.
        """
        self.ai_provider = ai_provider
        self.use_ai = use_ai and ai_provider is not None and ai_provider.is_available()
        self.image_dpi = image_dpi

    def transcribe_pdf(
        self, pdf_path: Path, image_dir: Path, *, context: str, inline_images: bool = False
    ) -> Optional[str]:
        """Rasterise and transcribe a PDF, returning None if rasterisation fails."""
        images = self.pdf_to_images(pdf_path, image_dir)
        if not images:
            return None
        if not self.use_ai or self.ai_provider is None:
            return ""

        # A box describes one rendered page. A merged PDF has no unambiguous page mapping.
        if inline_images and len(images) == 1:
            raw = self.ai_provider.transcribe_handwriting(
                images, context=context, inline_images=True
            )
            context += "\nKeep each [[rm-figure:...]] marker unchanged on its own line in place."
        else:
            raw = self.ai_provider.transcribe_handwriting(images, context=context)
        if not raw:
            return ""
        cleaned = self.ai_provider.cleanup_text(raw, context=context)
        if inline_images and FIGURE_MARKER.findall(cleaned) != FIGURE_MARKER.findall(raw):
            # Prefer the original transcription if cleanup dropped or altered coordinates.
            return raw
        return cleaned

    # ------------------------------------------------------------------
    # PDF → images
    # ------------------------------------------------------------------

    def pdf_to_images(self, pdf_path: Path, output_dir: Path) -> List[Path]:
        """Rasterise every page of *pdf_path* to a PNG file.

        Tries PyMuPDF first (pure pip, no system deps), then falls back to
        pdf2image + Poppler.

        Args:
            pdf_path: Path to the source PDF.
            output_dir: Directory where page images are written.

        Returns:
            Ordered list of image paths; empty list when neither renderer
            is available or conversion fails.
        """
        output_dir.mkdir(parents=True, exist_ok=True)

        # Try PyMuPDF first (preferred — no system dependencies)
        images = self._pdf_to_images_pymupdf(pdf_path, output_dir)
        if images:
            return images

        # Fallback to pdf2image + Poppler
        return self._pdf_to_images_pdf2image(pdf_path, output_dir)

    def _pdf_to_images_pymupdf(self, pdf_path: Path, output_dir: Path) -> List[Path]:
        """Rasterise PDF using PyMuPDF (fitz)."""
        try:
            import fitz  # type: ignore  # PyMuPDF
        except ImportError:
            logging.debug("PyMuPDF not installed, trying pdf2image fallback.")
            return []

        try:
            doc = fitz.open(str(pdf_path))
            image_paths: List[Path] = []
            zoom = self.image_dpi / 72.0  # PDF default is 72 DPI
            matrix = fitz.Matrix(zoom, zoom)

            for idx, page in enumerate(doc, start=1):
                pix = page.get_pixmap(matrix=matrix)
                img_path = output_dir / f"page_{idx:03d}.png"
                pix.save(str(img_path))
                image_paths.append(img_path)

            doc.close()
            logging.debug("PyMuPDF rasterised %d pages from %s", len(image_paths), pdf_path.name)
            return image_paths
        except Exception as exc:  # noqa: BLE001
            logging.error("PyMuPDF failed for %s: %s", pdf_path.name, exc)
            return []

    def _pdf_to_images_pdf2image(self, pdf_path: Path, output_dir: Path) -> List[Path]:
        """Rasterise PDF using pdf2image + Poppler (legacy fallback)."""
        try:
            from pdf2image import convert_from_path  # type: ignore
        except ImportError:
            logging.warning(
                "Neither PyMuPDF nor pdf2image is installed – cannot rasterise PDF. "
                "Run: pip install pymupdf  (recommended)"
            )
            return []

        try:
            pages = convert_from_path(str(pdf_path), dpi=self.image_dpi)
            image_paths: List[Path] = []
            for idx, page in enumerate(pages, start=1):
                img_path = output_dir / f"page_{idx:03d}.png"
                page.save(str(img_path), "PNG")
                image_paths.append(img_path)
            logging.debug("pdf2image rasterised %d pages from %s", len(image_paths), pdf_path.name)
            return image_paths
        except Exception as exc:  # noqa: BLE001
            logging.error("pdf2image failed for %s: %s", pdf_path.name, exc)
            return []
