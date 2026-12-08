"""
Tests for PDF rasterization in the OCR engine.
"""

import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner
from pypdf import PdfWriter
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


@pytest.mark.usefixtures("runtime_dir")
def test_test_md_transcribes_full_pages(tmp_path, monkeypatch):
    import reMarkableSync as entry

    pdf = tmp_path / "sample.pdf"
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=360, height=1800)
    writer.write(pdf)

    provider = MagicMock(model="test-model")
    provider.transcribe_handwriting.return_value = "Raw text"
    provider.cleanup_text.return_value = "Clean Markdown"
    monkeypatch.setattr(entry, "print_header", lambda: None)
    monkeypatch.setattr(entry, "check_config_compatibility", lambda: True)
    monkeypatch.setattr("remarkablesync.config.load_config", lambda: {})
    monkeypatch.setattr("remarkablesync.ai.get_provider", lambda *args, **kwargs: provider)

    images_dir = tmp_path / "images"
    output = tmp_path / "output.md"
    result = CliRunner().invoke(
        entry.cli,
        [
            "test-md",
            str(pdf),
            "--dpi",
            "72",
            "--keep-images",
            str(images_dir),
            "--output",
            str(output),
            "--ai-api-key",
            "test-key",
        ],
    )

    assert result.exit_code == 0, result.output
    images = [images_dir / "page_001.png", images_dir / "page_002.png"]
    assert sorted(images_dir.iterdir()) == images
    provider.transcribe_handwriting.assert_called_once_with(images, context=pdf.stem)
    provider.cleanup_text.assert_called_once_with("Raw text", context=pdf.stem)
    assert output.read_text(encoding="utf-8") == "Clean Markdown"
