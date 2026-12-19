"""Issue #36: mix drawings and images with transcribed text in an Obsidian vault."""

import json
from unittest.mock import MagicMock

import pytest
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from remarkablesync.ai.base_provider import get_transcription_prompt
from remarkablesync.markdown_images import resolve_attachment_folder
from remarkablesync.ocr import OCREngine
from remarkablesync.pdf_md_converter import MarkdownExporter

NOTEBOOK = {"name": "Field notes", "uuid": "nb", "folder_path": "Travel"}


@pytest.fixture
def mixed_page(tmp_path):
    # Synthetic version of the reporter's layout. Handwriting and drawings can
    # both be strokes, so test rendered content including a vector and a bitmap.
    pdf = tmp_path / "page-id.pdf"
    page = Canvas(str(pdf), pagesize=(200, 400))
    page.drawString(10, 375, "Plan")
    page.drawString(10, 345, "Sketch")
    page.setFillColorRGB(1, 0, 0)
    page.circle(50, 300, 18, fill=1)
    page.drawString(10, 225, "Photo")
    page.drawInlineImage(Image.new("RGB", (60, 60), "blue"), 120, 70)
    page.drawString(10, 20, "End")
    page.save()
    return pdf


def _engine(text):
    provider = MagicMock(model="vision")
    provider.transcribe_handwriting.return_value = text
    provider.cleanup_text.side_effect = lambda raw, **kwargs: raw
    return OCREngine(provider, image_dpi=72)


def test_inline_figures_in_obsidian_subfolder(tmp_path, mixed_page):
    settings = tmp_path / ".obsidian"
    settings.mkdir()
    (settings / "app.json").write_text(
        json.dumps({"attachmentFolderPath": "./My stuff/Art (#1)"}), encoding="utf-8"
    )
    raw = "# Plan\nSketch\n[[rm-figure:100,175,400,325]]\nPhoto\n[[rm-figure:600, 675, 900, 825]]\nEnd"
    engine = _engine(raw)
    exporter = MarkdownExporter(tmp_path / "Notes", tmp_path, engine, inline_images=True)
    directory = exporter.export_notebook(NOTEBOOK, mixed_page, page_pdfs=[mixed_page])
    assert directory == tmp_path / "Notes" / "Travel" / "Field notes"
    assert engine.ai_provider.transcribe_handwriting.call_args.kwargs["inline_images"]
    note = directory / "001 - Plan.md"
    body = note.read_text(encoding="utf-8").split("---\n", 2)[2]
    assert [line for line in body.splitlines() if line] == [
        "Sketch",
        "![figure 1](My%20stuff/Art%20%28%231%29/figure_page-id_001.png)",
        "Photo",
        "![figure 2](My%20stuff/Art%20%28%231%29/figure_page-id_002.png)",
        "End",
    ]
    assert len(list(directory.rglob("*.png"))) == 2
    for index, color in enumerate([(255, 0, 0), (0, 0, 255)], start=1):
        with Image.open(
            directory / "My stuff" / "Art (#1)" / f"figure_page-id_{index:03d}.png"
        ) as image:
            assert 125 <= image.width <= 126 and 125 <= image.height <= 126
            assert image.getpixel((62, 62)) == color

    # A cleanup model may discard markers. Retain the original text and crops.
    engine.ai_provider.cleanup_text.side_effect = None
    engine.ai_provider.cleanup_text.return_value = "Plan"
    exporter.export_notebook(NOTEBOOK, mixed_page, page_pdfs=[mixed_page], force=True)
    assert note.read_text(encoding="utf-8").endswith(body)
    assert len(list(directory.rglob("*.png"))) == 2


@pytest.mark.parametrize(
    "marker", ["", "[[rm-figure:0,0,1001,300]]", "[[rm-figure:9,0,2,1]]", "[[rm-figure:../bad]]"]
)
def test_missing_or_invalid_boxes_keep_page(tmp_path, mixed_page, marker):
    engine = _engine(f"{marker}\nPlan")
    exporter = MarkdownExporter(
        tmp_path / "out", tmp_path, engine, inline_images=True, attachment_folder="My Art"
    )
    directory = exporter.export_notebook(NOTEBOOK, mixed_page, page_pdfs=[mixed_page])
    note = (directory / "001 - Plan.md").read_text(encoding="utf-8")
    assert "rm-figure" not in note
    assert "Plan\n\n![page 1](My%20Art/page_page-id.png)" in note
    assert (directory / "My Art" / "page_page-id.png").exists()


@pytest.mark.parametrize("embed", [False, True])
def test_default_and_disabled_images(tmp_path, mixed_page, embed):
    engine = _engine("Plan")
    exporter = MarkdownExporter(
        tmp_path / "out", tmp_path, engine, embed_images=embed, inline_images=not embed
    )
    directory = exporter.export_notebook(NOTEBOOK, mixed_page, page_pdfs=[mixed_page])
    note = (directory / "001 - Plan.md").read_text(encoding="utf-8")
    assert "inline_images" not in engine.ai_provider.transcribe_handwriting.call_args.kwargs
    assert ("![page 1](_images/page_page-id.png)" in note) == embed
    assert (directory / "_images" / "page_page-id.png").exists() == embed


@pytest.mark.parametrize("folder", ["../escape", "/root", r"C:\Bad", "a/../b", "."])
def test_unsafe_attachment_folder_uses_default(tmp_path, folder):
    assert resolve_attachment_folder(tmp_path, folder, True).as_posix() == "_images"


def test_attachment_symlink_cannot_escape_or_checkpoint(tmp_path, mixed_page):
    engine = _engine("Plan")
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, engine, inline_images=True)
    directory = exporter.export_notebook(NOTEBOOK, mixed_page, page_pdfs=[mixed_page])
    exporter = MarkdownExporter(
        tmp_path / "out", tmp_path, engine, inline_images=True, attachment_folder="External"
    )
    try:
        (directory / exporter.attachment_folder).symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    checkpoint = MagicMock()
    engine.ai_provider.transcribe_handwriting.return_value = "Changed"
    assert (
        exporter.export_notebook(
            NOTEBOOK, mixed_page, page_pdfs=[mixed_page], on_page_exported=checkpoint
        )
        is None
    )
    assert (directory / "001 - Plan.md").exists()
    assert not (tmp_path / "page_page-id.png").exists()
    checkpoint.assert_not_called()


def test_inline_prompt_is_opt_in(monkeypatch):
    monkeypatch.setattr("remarkablesync.config.load_custom_instructions", lambda: "Use UK spelling")
    default = get_transcription_prompt()
    inline = get_transcription_prompt(inline_images=True)
    assert "briefly describe" in default and "rm-figure" not in default
    assert "briefly describe" not in inline and "rm-figure" in inline
    assert inline.endswith("Use UK spelling")


def test_inline_without_ocr_keeps_all_merged_pages(tmp_path):
    pdf = tmp_path / "merged.pdf"
    canvas = Canvas(str(pdf), pagesize=(120, 180))
    for label in ("First", "Second"):
        canvas.drawString(10, 90, label)
        canvas.showPage()
    canvas.save()
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, inline_images=True)
    directory = exporter.export_notebook(NOTEBOOK, pdf)
    note = (directory / "001.md").read_text(encoding="utf-8")
    for number in (1, 2):
        assert f"![page {number}](_images/page_{number:03d}.png)" in note
        assert (directory / "_images" / f"page_{number:03d}.png").exists()
