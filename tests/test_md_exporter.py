"""Tests for the Markdown exporter."""

import json
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from src.ai.base_provider import AIRateLimitError
from src.hybrid_converter import find_notebooks
from src.pdf_md_converter import MarkdownExporter, _file_hash
from src.utils import sanitize_name


def test_export_all_defers_remaining_notebooks_until_next_run(tmp_path):
    notebooks = [_make_notebook("First", "first"), _make_notebook("Second", "second")]
    pages = {"first": [tmp_path / "a.pdf", tmp_path / "b.pdf"], "second": [tmp_path / "c.pdf"]}
    for pdfs in pages.values():
        for pdf in pdfs:
            _write_dummy_pdf(pdf)
    ocr = MagicMock()
    ocr.pdf_to_images.return_value = [tmp_path / "image.png"]
    transcribe = ocr.ai_provider.transcribe_handwriting
    transcribe.side_effect = AIRateLimitError("Too many requests", retry_after=60)
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, ocr_engine=ocr, embed_images=False)
    checkpoint = MagicMock()

    result = exporter.export_all(
        notebooks, tmp_path, converted_pages=pages, on_page_exported=checkpoint
    )

    assert result == (0, 2, [])
    transcribe.assert_called_once()
    assert exporter.failed_pages == 3
    checkpoint.assert_not_called()

    transcribe.reset_mock(side_effect=True)
    transcribe.return_value = ""
    exported, skipped, _ = exporter.export_all(notebooks, tmp_path, converted_pages=pages)

    assert (exported, skipped) == (2, 0)
    assert transcribe.call_count == 3


def test_page_frontmatter_round_trips_and_reexport_replaces_note(tmp_path):
    pdf = tmp_path / "001.pdf"
    _write_dummy_pdf(pdf)
    notebook = _make_notebook("Project: X #1", "0001", "[Archive]/&Planning")
    ocr = MagicMock()
    ocr.pdf_to_images.return_value = [tmp_path / "image.png"]
    ocr.ai_provider.cleanup_text.return_value = '# He said "hi" \\ café\nPage body'
    ocr.ai_provider.model = "provider: model #1"
    tags = ["#topic", "*reference", "&team", "true", "2024-01-01", "line 1\n---\nline 3"]
    exporter = MarkdownExporter(
        tmp_path / "out", tmp_path, ocr_engine=ocr, tags=tags, embed_images=False
    )

    folder = exporter.export_notebook(notebook, pdf, page_pdfs=[pdf])
    (note,) = folder.glob("*.md")
    lines = note.read_text(encoding="utf-8").splitlines()
    closing = lines.index("---", 1)
    assert lines[0] == "---"
    assert yaml.safe_load("\n".join(lines[1:closing])) == {
        "title": 'He said "hi" \\ café',
        "source": "reMarkable",
        "remarkable_id": "0001",
        "notebook": "Project: X #1",
        "folder": "[Archive]/&Planning",
        "page": 1,
        "remarkable_page_id": "001",
        "ai_provider": "MagicMock",
        "ai_model": "provider: model #1",
        "tags": tags,
    }
    assert lines[closing + 1 :] == ["", "Page body", ""]

    ocr.ai_provider.cleanup_text.return_value = "# Revised title"
    exporter.export_notebook(notebook, pdf, force=True, page_pdfs=[pdf])
    assert [path.name for path in folder.glob("*.md")] == ["001 - Revised title.md"]


@pytest.mark.parametrize("separator", ["\x85", "\u2028", "\u2029"], ids=["NEL", "LS", "PS"])
def test_page_frontmatter_preserves_unicode_line_separators(tmp_path, separator):
    pdf = tmp_path / "001.pdf"
    _write_dummy_pdf(pdf)
    name = f"Résumé{separator}notes"
    tag = f"before{separator}---{separator}after"
    notebook = _make_notebook(name, "note-id")
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, tags=[tag], embed_images=False)

    folder = exporter.export_notebook(notebook, pdf, page_pdfs=[pdf])
    (note,) = folder.glob("*.md")
    lines = note.read_text(encoding="utf-8").split("\n")
    assert lines[0] == "---"
    closing = lines.index("---", 1)
    frontmatter = "\n".join(lines[1:closing])
    fields = yaml.safe_load(frontmatter)
    assert fields["notebook"] == name
    assert fields["tags"] == [tag]
    assert separator not in frontmatter
    assert "Résumé" in frontmatter


def test_reexport_replaces_legacy_note_with_invalid_frontmatter(tmp_path):
    pdf = tmp_path / "page.pdf"
    _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "note-id")
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, embed_images=False)
    folder = exporter.output_dir / "Note"
    folder.mkdir()
    (folder / "001 - Old.md").write_text(
        '---\ntitle: "He said "hi""\nsource: reMarkable\nremarkable_id: note-id\n'
        "notebook: Project: X #1\npage: 1\nremarkable_page_id: page\n---\n",
        encoding="utf-8",
    )

    exporter.export_notebook(notebook, pdf, force=True, page_pdfs=[pdf])
    assert [path.name for path in folder.glob("*.md")] == ["001.md"]


@pytest.mark.parametrize(
    ("timestamps", "expected"),
    [
        ({"createdTime": "1700000000000", "lastModified": "1720000000000"}, date(2023, 11, 14)),
        ({"createdTime": "invalid", "lastModified": 1720000000000}, date(2024, 7, 3)),
        ({}, None),
    ],
)
def test_page_created_date_comes_from_backup_metadata(tmp_path, timestamps, expected):
    pdf = tmp_path / "Notebooks" / "note-id" / "page.pdf"
    _write_dummy_pdf(pdf)
    pdf.parent.with_suffix(".metadata").write_text(
        json.dumps({"type": "DocumentType", "visibleName": "Note", **timestamps}),
        encoding="utf-8",
    )
    (notebook,) = find_notebooks(tmp_path)
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, embed_images=False)

    for force in (False, True):
        folder = exporter.export_notebook(notebook, pdf, force=force, page_pdfs=[pdf])
        (note,) = folder.glob("*.md")
        fields = yaml.safe_load(note.read_text(encoding="utf-8").split("---\n")[1])
        if expected is None:
            assert "created" not in fields
        else:
            assert fields["created"] == expected


def test_failed_ocr_is_not_reported_as_a_successful_export(tmp_path):
    from src.ai.base_provider import AIProviderError

    pdf = tmp_path / "page.pdf"
    _write_dummy_pdf(pdf)
    ocr = MagicMock()
    ocr.pdf_to_images.return_value = [tmp_path / "image.png"]
    ocr.ai_provider.transcribe_handwriting.side_effect = AIProviderError("API rejected request")
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, ocr_engine=ocr, embed_images=False)

    result = exporter.export_notebook(_make_notebook("Failed note", "failed"), pdf)

    assert result is None
    assert exporter.failed_pages == 1
    assert not list((tmp_path / "out" / "Failed note").glob("*.md"))


def test_forced_export_counts_all_pages_in_ocr_progress(tmp_path, caplog):
    pdf = tmp_path / "page.pdf"
    _write_dummy_pdf(pdf)
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, embed_images=False)

    with caplog.at_level("INFO"):
        exported, skipped, _ = exporter.export_all(
            [_make_notebook("Forced note", "forced")],
            tmp_path,
            force=True,
            converted_pages={"forced": [pdf]},
            updated_pages={},
        )

    assert (exported, skipped) == (1, 0)
    assert "OCR page 1 of 1" in caplog.text


def test_reexport_replaces_previous_title_and_preserves_unrelated_notes(tmp_path):
    pdf = tmp_path / "page-a.pdf"
    _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "notebook-a")
    ocr = MagicMock()
    ocr.pdf_to_images.return_value = [tmp_path / "image.png"]
    ocr.ai_provider.cleanup_text.side_effect = ["# Title v1", "# Title v2"]
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, ocr_engine=ocr, embed_images=False)

    folder = exporter.export_notebook(notebook, pdf, page_pdfs=[pdf])
    unrelated = folder / "001 - My notes.md"
    unrelated.write_text("My notes", encoding="utf-8")
    exporter.export_notebook(notebook, pdf, force=True, page_pdfs=[pdf])

    assert {path.name for path in folder.glob("*.md")} == {"001 - Title v2.md", unrelated.name}
    assert unrelated.read_text(encoding="utf-8") == "My notes"


def test_reorder_and_insert_only_transcribes_the_new_page(tmp_path):
    first, second, inserted = [tmp_path / f"page-{letter}.pdf" for letter in "abc"]
    for pdf in (first, second, inserted):
        _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "notebook-a")
    ocr = MagicMock()
    ocr.pdf_to_images.return_value = [tmp_path / "image.png"]
    ocr.ai_provider.cleanup_text.side_effect = [
        "# Same title\nFirst body",
        "# Same title\nSecond body",
        "# Inserted title\nNew body",
    ]
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, ocr_engine=ocr, embed_images=False)
    folder = exporter.export_notebook(notebook, first, page_pdfs=[first, second])
    note = folder / "002 - Same title.md"
    edited = note.read_bytes().replace(b"Second body", b"Second body\r\nMy edit")
    note.write_bytes(edited)
    ocr.reset_mock()

    exported, skipped, _ = exporter.export_all(
        [notebook],
        tmp_path,
        converted_pages={"notebook-a": [second, inserted, first]},
        updated_pages={"notebook-a": {inserted.stem}},
    )

    assert (exported, skipped) == (1, 0)
    ocr.ai_provider.transcribe_handwriting.assert_called_once()
    assert ocr.pdf_to_images.call_args.args[0] == inserted
    assert {path.name[:3] for path in folder.glob("*.md")} == {"001", "002", "003"}
    assert len(list(folder.glob("*.md"))) == 3
    moved = next(folder.glob("001 - *.md"))
    assert moved.read_bytes() == edited.replace(b"\npage: 2\n", b"\npage: 1\n")
    assert "First body" in (folder / "003 - Same title.md").read_text(encoding="utf-8")

    ocr.reset_mock()
    exported, skipped, _ = exporter.export_all(
        [notebook],
        tmp_path,
        converted_pages={"notebook-a": [first, inserted, second]},
        updated_pages={},
    )

    assert (exported, skipped) == (1, 0)
    ocr.ai_provider.transcribe_handwriting.assert_not_called()
    moved = next(folder.glob("003 - *.md"))
    assert moved.read_bytes() == edited.replace(b"\npage: 2\n", b"\npage: 3\n")


def test_incremental_export_preserves_unchanged_legacy_notes(tmp_path):
    pages = [tmp_path / f"page-{letter}.pdf" for letter in "abc"]
    for pdf in pages:
        _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "notebook-a")
    ocr = MagicMock()
    ocr.pdf_to_images.return_value = [tmp_path / "image.png"]
    ocr.ai_provider.cleanup_text.return_value = "# Updated title"
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, ocr_engine=ocr, embed_images=False)
    folder = exporter.output_dir / "Note"
    folder.mkdir()
    legacy_notes = {}
    for position in range(1, 4):
        path = folder / f"{position:03d} - Old title.md"
        content = (
            f"---\nsource: reMarkable\nremarkable_id: notebook-a\npage: {position}\n---\n"
            f"Old body {position}\nMy edit\n"
        ).encode()
        path.write_bytes(content)
        legacy_notes[path] = content

    exporter.export_notebook(notebook, pages[0], page_pdfs=pages, changed_page_ids={pages[0].stem})

    ocr.ai_provider.transcribe_handwriting.assert_called_once()
    assert ocr.pdf_to_images.call_args.args[0] == pages[0]
    assert "remarkable_page_id: page-a" in (folder / "001 - Updated title.md").read_text(
        encoding="utf-8"
    )
    for path, content in legacy_notes.items():
        assert path.read_bytes() == content


def test_inserting_a_page_preserves_an_unidentified_legacy_note_at_that_position(tmp_path):
    first, inserted = [tmp_path / f"page-{letter}.pdf" for letter in "ab"]
    for pdf in (first, inserted):
        _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "notebook-a")
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, embed_images=False)
    folder = exporter.export_notebook(notebook, first)
    legacy = folder / "001.md"
    edited = legacy.read_bytes() + b"My edit"
    legacy.write_bytes(edited)

    exporter.export_notebook(
        notebook, first, page_pdfs=[inserted, first], changed_page_ids={inserted.stem}
    )

    assert legacy.read_bytes() == edited
    assert "remarkable_page_id: page-b" in (folder / "001 - Page (1).md").read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize("order", ["bc", "ba"])
def test_edit_after_legacy_page_layout_changes_preserves_all_old_notes(tmp_path, order):
    legacy_order = "abc" if order == "bc" else "ab"
    pages = {letter: tmp_path / f"page-{letter}.pdf" for letter in legacy_order}
    for pdf in pages.values():
        _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "notebook-a")
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, embed_images=False)
    folder = exporter.output_dir / "Note"
    folder.mkdir()
    legacy = {}
    for position, letter in enumerate(legacy_order, start=1):
        path = folder / f"{position:03d}.md"
        content = (
            f"---\nsource: reMarkable\nremarkable_id: notebook-a\npage: {position}\n---\n"
            f"My edits for page {letter}\n"
        ).encode()
        path.write_bytes(content)
        legacy[path] = content

    changed = "c" if order == "bc" else "b"
    exporter.export_notebook(
        notebook,
        pages[order[0]],
        page_pdfs=[pages[letter] for letter in order],
        changed_page_ids={pages[changed].stem},
    )

    assert len(list(folder.glob("*.md"))) == len(legacy) + 1
    for path, content in legacy.items():
        assert path.read_bytes() == content
    new_note = (set(folder.glob("*.md")) - legacy.keys()).pop()
    assert f"remarkable_page_id: page-{changed}" in new_note.read_text(encoding="utf-8")


def test_renamed_notebook_exports_missing_notes_after_metadata_only_update(tmp_path):
    pages = [tmp_path / f"page-{letter}.pdf" for letter in "ab"]
    for pdf in pages:
        _write_dummy_pdf(pdf)
    ocr = MagicMock()
    ocr.pdf_to_images.return_value = [tmp_path / "image.png"]
    ocr.ai_provider.cleanup_text.return_value = "# Page title"
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, ocr_engine=ocr, embed_images=False)
    old = _make_notebook("Old name", "notebook-a")
    original = exporter.export_notebook(old, pages[0], page_pdfs=pages)
    ocr.reset_mock()

    renamed = _make_notebook("New name", "notebook-a", "New folder")
    exported, skipped, directories = exporter.export_all(
        [renamed], tmp_path, converted_pages={"notebook-a": pages}, updated_pages={}
    )

    assert (exported, skipped) == (1, 0)
    assert directories == [exporter.output_dir / "New folder" / "New name"]
    assert len(list(directories[0].glob("*.md"))) == 2
    assert len(list(original.glob("*.md"))) == 2
    assert ocr.ai_provider.transcribe_handwriting.call_count == 2


@pytest.mark.parametrize("reordered", [False, True], ids=["unchanged", "reordered"])
def test_unchanged_page_preserves_user_copy_and_moves_expected_note(tmp_path, reordered):
    first, second = [tmp_path / f"page-{letter}.pdf" for letter in "ab"]
    for pdf in (first, second):
        _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "notebook-a")
    ocr = MagicMock()
    ocr.pdf_to_images.return_value = [tmp_path / "image.png"]
    ocr.ai_provider.cleanup_text.side_effect = ["# T1", "# T2"]
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, ocr_engine=ocr, embed_images=False)
    folder = exporter.export_notebook(notebook, first, page_pdfs=[first, second])
    original = folder / "001 - T1.md"
    user_copy = folder / "001 - T1 1.md"
    content = original.read_bytes()
    edited_copy = content + b"Extra edits in Obsidian\n"
    user_copy.write_bytes(edited_copy)
    ocr.reset_mock()

    pages = [second, first] if reordered else [first, second]
    assert (
        exporter.export_notebook(notebook, first, page_pdfs=pages, changed_page_ids=set()) == folder
    )

    assert user_copy.read_bytes() == edited_copy
    if reordered:
        assert not original.exists()
        assert (folder / "002 - T1.md").read_bytes() == content.replace(
            b"\npage: 1\n", b"\npage: 2\n"
        )
    else:
        assert original.read_bytes() == content
    ocr.ai_provider.transcribe_handwriting.assert_not_called()


def test_failed_note_replacement_preserves_previous_file_and_cleans_staging(tmp_path):
    pdf = tmp_path / "page-a.pdf"
    _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "notebook-a")
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, embed_images=False)
    folder = exporter.export_notebook(notebook, pdf, page_pdfs=[pdf])
    previous = folder / "001.md"
    content = previous.read_bytes()

    with patch.object(Path, "replace", side_effect=OSError("replace failed")):
        assert exporter.export_notebook(notebook, pdf, force=True, page_pdfs=[pdf]) is None

    assert previous.read_bytes() == content
    assert list(folder.iterdir()) == [previous]


def test_filtered_export_preserves_the_page_position(tmp_path):
    first = tmp_path / "page-a.pdf"
    second = tmp_path / "page-b.pdf"
    for pdf in (first, second):
        _write_dummy_pdf(pdf)
    notebook = _make_notebook("Note", "notebook-a")
    exporter = MarkdownExporter(tmp_path / "out", tmp_path, embed_images=False)
    folder = exporter.export_notebook(notebook, first, page_pdfs=[first, second])

    exported, skipped, _ = exporter.export_all(
        [notebook], tmp_path, converted_pages={"notebook-a": [first, second]}, page_filter=2
    )

    assert (exported, skipped) == (1, 0)
    assert sorted(path.name for path in folder.glob("*.md")) == ["001.md", "002.md"]
    assert "remarkable_page_id: page-a" in (folder / "001.md").read_text(encoding="utf-8")
    assert "remarkable_page_id: page-b" in (folder / "002.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_notebook(name: str, uuid: str, folder_path: str = "") -> dict:
    return {
        "uuid": uuid,
        "name": name,
        "type": "DocumentType",
        "folder_path": folder_path,
    }


def _write_dummy_pdf(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4 dummy content for testing")


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------


class TestSafeName:
    def test_replaces_illegal_fs_chars_with_hyphen(self):
        assert sanitize_name("Hello/World!") == "Hello-World!"

    def test_preserves_spaces_hyphens_underscores(self):
        assert sanitize_name("Hello World - Test_1") == "Hello World - Test_1"

    def test_preserves_parens_ampersand_dot(self):
        assert sanitize_name("Q&A (2024).notes") == "Q&A (2024).notes"

    def test_replaces_colon(self):
        assert sanitize_name("1:1") == "1-1"

    def test_empty_string(self):
        assert sanitize_name("") == ""

    def test_strips_whitespace(self):
        assert sanitize_name("  hello  ") == "hello"


class TestExtractTitle:
    """Tests for MarkdownExporter._extract_title date + title logic."""

    _et = staticmethod(MarkdownExporter._extract_title)

    def test_date_and_title(self):
        text = "8/27/24\n## Meeting Notes\nSome content"
        assert self._et(text, 1) == "2024-08-27 - Meeting Notes"

    def test_iso_date_and_title(self):
        text = "2024-01-15\n# Sprint Review\nDetails"
        assert self._et(text, 3) == "2024-01-15 - Sprint Review"

    def test_date_only(self):
        text = "8/27/24\n"
        assert self._et(text, 5) == "2024-08-27"

    def test_title_only(self):
        text = "# Weekly Standup\nNotes from the call"
        assert self._et(text, 2) == "Weekly Standup"

    def test_no_date_no_heading(self):
        text = "Just some text on the page"
        assert self._et(text, 4) == "Just some text on the page"

    def test_empty_text(self):
        assert self._et("", 7) == ""

    def test_whitespace_only(self):
        assert self._et("   \n\n  ", 3) == ""

    def test_mm_dd_yyyy_format(self):
        text = "12/25/2024\n# Christmas Plans"
        assert self._et(text, 1) == "2024-12-25 - Christmas Plans"

    def test_date_line_skipped_for_title(self):
        """A line that is *only* a date should not become the title."""
        text = "8/27/24\nReal title here"
        assert self._et(text, 1) == "2024-08-27 - Real title here"


class TestFileHash:
    def test_consistent_hash(self, tmp_path):
        f = tmp_path / "test.txt"
        f.write_text("hello world", encoding="utf-8")
        h1 = _file_hash(f)
        h2 = _file_hash(f)
        assert h1 == h2
        assert len(h1) == 32  # MD5 hex digest

    def test_different_content_different_hash(self, tmp_path):
        f1 = tmp_path / "a.txt"
        f2 = tmp_path / "b.txt"
        f1.write_text("hello", encoding="utf-8")
        f2.write_text("world", encoding="utf-8")
        assert _file_hash(f1) != _file_hash(f2)


# ---------------------------------------------------------------------------
# MarkdownExporter
# ---------------------------------------------------------------------------


class TestMarkdownExporter:
    def _make_exporter(
        self, output_dir: Path, backup_dir: Path, ocr_engine=None
    ) -> MarkdownExporter:
        return MarkdownExporter(
            output_dir=output_dir,
            backup_dir=backup_dir,
            ocr_engine=ocr_engine,
            tags=["remarkable", "test"],
            embed_images=False,  # skip image export in unit tests
        )

    def test_creates_output_dir(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()
        self._make_exporter(output_dir, backup)
        assert output_dir.exists()

    def test_state_file_created_after_export(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()

        notebook = _make_notebook("My Note", "uuid-1234")
        pdf = backup / "My Note.pdf"
        _write_dummy_pdf(pdf)

        exp = self._make_exporter(output_dir, backup)
        result = exp.export_notebook(notebook, pdf)

        assert result is not None
        assert Path(result).exists()

    def test_markdown_file_created(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()

        notebook = _make_notebook("Shopping List", "uuid-5678")
        pdf = backup / "Shopping List.pdf"
        _write_dummy_pdf(pdf)

        exp = self._make_exporter(output_dir, backup)
        result = exp.export_notebook(notebook, pdf)

        assert result is not None
        assert Path(result).exists()
        # Result is now a folder; find the .md inside
        md_files = list(Path(result).glob("*.md"))
        assert len(md_files) >= 1
        content = md_files[0].read_text(encoding="utf-8")
        assert "Shopping List" in content
        assert "remarkable_id: uuid-5678" in content

    def test_frontmatter_contains_tags(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()

        notebook = _make_notebook("Tagged Note", "uuid-9999")
        pdf = backup / "Tagged Note.pdf"
        _write_dummy_pdf(pdf)

        exp = self._make_exporter(output_dir, backup)
        result = exp.export_notebook(notebook, pdf)

        md_files = list(Path(result).glob("*.md"))
        content = md_files[0].read_text(encoding="utf-8")
        assert yaml.safe_load(content.split("---\n")[1])["tags"] == ["remarkable", "test"]

    def test_incremental_skip_unchanged(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()

        notebook = _make_notebook("Repeated Note", "uuid-repeat")
        pdf = backup / "Repeated Note.pdf"
        _write_dummy_pdf(pdf)

        exp = self._make_exporter(output_dir, backup)
        result1 = exp.export_notebook(notebook, pdf)
        assert result1 is not None

        import time

        time.sleep(0.05)

        # Second export – unchanged PDF should be skipped
        exp2 = self._make_exporter(output_dir, backup)
        result2 = exp2.export_notebook(notebook, pdf)
        # Should return the cached path (skip)
        assert result2 is not None

    def test_force_re_exports_unchanged(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()

        notebook = _make_notebook("Force Note", "uuid-force")
        pdf = backup / "Force Note.pdf"
        _write_dummy_pdf(pdf)

        exp = self._make_exporter(output_dir, backup)
        exp.export_notebook(notebook, pdf)

        # Force re-export
        exp2 = self._make_exporter(output_dir, backup)
        result = exp2.export_notebook(notebook, pdf, force=True)
        assert result is not None

    def test_folder_hierarchy_respected(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()

        notebook = _make_notebook("Deep Note", "uuid-deep", folder_path="Work/Projects")
        pdf = backup / "Deep Note.pdf"
        _write_dummy_pdf(pdf)

        exp = self._make_exporter(output_dir, backup)
        result = exp.export_notebook(notebook, pdf)

        assert result is not None
        # Notebook folder should be under Work/Projects/
        expected_dir = output_dir / "Work" / "Projects" / "Deep Note"
        assert expected_dir.exists()
        assert Path(result) == expected_dir

    def test_ocr_text_included_in_markdown(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()

        notebook = _make_notebook("OCR Note", "uuid-ocr")
        pdf = backup / "OCR Note.pdf"
        _write_dummy_pdf(pdf)

        mock_provider = MagicMock()
        mock_provider.transcribe_handwriting.return_value = "## Heading\n\nProcessed text."
        mock_provider.cleanup_text.return_value = "## Heading\n\nProcessed text."

        mock_ocr = MagicMock()
        mock_ocr.use_ai = True
        mock_ocr.ai_provider = mock_provider
        mock_ocr.pdf_to_images.return_value = [Path("fake_image.png")]

        exp = MarkdownExporter(
            output_dir=output_dir,
            backup_dir=backup,
            ocr_engine=mock_ocr,
            embed_images=False,
        )
        result = exp.export_notebook(notebook, pdf)

        assert result is not None
        # Find the generated .md file in the notebook folder
        md_files = list(Path(result).glob("*.md"))
        assert len(md_files) >= 1
        content = md_files[0].read_text(encoding="utf-8")
        assert "Processed text." in content

    def test_export_all_returns_counts(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()
        pdf_dir = backup / "PDF"

        notebooks = [
            _make_notebook("Note A", "uuid-a"),
            _make_notebook("Note B", "uuid-b"),
        ]
        for nb in notebooks:
            pdf = pdf_dir / f"{nb['name']}.pdf"
            _write_dummy_pdf(pdf)

        exp = self._make_exporter(output_dir, backup)
        exported, skipped, _dirs = exp.export_all(notebooks, pdf_dir)
        assert exported == 2
        assert skipped == 0

    def test_export_all_skips_collection_type(self, tmp_path):
        output_dir = tmp_path / "output"
        backup = tmp_path / "backup"
        backup.mkdir()
        pdf_dir = backup / "PDF"
        pdf_dir.mkdir()

        notebooks = [
            {"uuid": "folder-1", "name": "Work", "type": "CollectionType", "folder_path": ""},
            _make_notebook("My Note", "uuid-n"),
        ]
        pdf = pdf_dir / "My Note.pdf"
        _write_dummy_pdf(pdf)

        exp = self._make_exporter(output_dir, backup)
        exported, skipped, _dirs = exp.export_all(notebooks, pdf_dir)
        assert exported == 1  # only the document, not the folder
