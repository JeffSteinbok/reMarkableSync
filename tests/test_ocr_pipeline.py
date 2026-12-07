"""
Tests for PDF rasterization in the OCR engine.
"""

import tempfile
from pathlib import Path

import pytest
from reportlab.pdfgen import canvas


@pytest.fixture
def sample_pdf(tmp_path):
    pdf_path = tmp_path / "sample_test.pdf"
    pdf = canvas.Canvas(str(pdf_path), pagesize=(360, 240))
    pdf.drawString(36, 180, "Buy groceries")
    pdf.drawString(36, 160, "Call dentist")
    pdf.save()
    return pdf_path


class TestOCREngine:
    """Tests for OCREngine rasterization."""

    def test_pdf_to_images_pymupdf(self, sample_pdf):
        """PyMuPDF renders a test PDF to PNG images."""
        from remarkablesync.ocr.ocr_engine import OCREngine

        engine = OCREngine(image_dpi=72)
        with tempfile.TemporaryDirectory() as tmp:
            images = engine.pdf_to_images(sample_pdf, Path(tmp))
            assert len(images) >= 1
            for img in images:
                assert img.exists()
                assert img.suffix == ".png"
                assert img.stat().st_size > 100
