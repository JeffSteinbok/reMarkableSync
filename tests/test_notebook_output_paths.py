"""Regression tests for export paths shared by notebook names."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from pypdf import PdfReader, PdfWriter

from remarkablesync.commands.pipeline import run_pipeline
from remarkablesync.rm_pdf_converter import run_conversion
from remarkablesync.utils.output_paths import NotebookOutputPaths


def _metadata(
    backup: Path, uuid: str, name: str, *, folder: bool = False, parent: str = "work"
) -> None:
    (backup / "Notebooks").mkdir(parents=True, exist_ok=True)
    (backup / "Notebooks" / f"{uuid}.metadata").write_text(
        json.dumps(
            {
                "type": "CollectionType" if folder else "DocumentType",
                "visibleName": name,
                "parent": "" if folder else parent,
            }
        ),
        encoding="utf-8",
    )


def _notebook(backup: Path, uuid: str, name: str, width: int, *, parent: str = "work") -> None:
    _metadata(backup, uuid, name, parent=parent)
    directory = backup / "Notebooks" / uuid
    directory.mkdir()
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=100)
    writer.write(str(directory / "source.pdf"))


@pytest.mark.parametrize("names", [("Notes", "Notes"), ("Notes:A", "Notes?A")])
def test_collisions_survive_filtered_conversion_and_markdown_export(tmp_path, monkeypatch, names):
    first, second = "aaaaaaaa-first", "aaaaaaaa-second"
    backup = tmp_path / "backup"
    _metadata(backup, "work", "Work", folder=True)
    _notebook(backup, first, names[0], 100)
    _notebook(backup, second, names[1], 200)
    _notebook(backup, "unique", "Unique", 300)
    pdf_dir = tmp_path / "pdf"
    md_dir = tmp_path / "markdown"
    base = "Notes-A" if ":" in names[0] else "Notes"

    # Both the old ambiguous path and the first UUID suffix can already be occupied.
    for stem in (base, f"{base} (aaaaaaaa)"):
        pdf = pdf_dir / "Work" / f"{stem}.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"Existing PDF")
        note = md_dir / "Work" / stem / "001 - Page 1.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_bytes(b"Existing note")

    success, _, selected_paths = run_conversion(backup, pdf_dir, notebook_filter=second)
    assert success
    assert PdfReader(str(selected_paths[0])).pages[0].mediabox.width == 200

    success, _, all_paths = run_conversion(backup, pdf_dir)
    assert success
    assert len(set(all_paths)) == 3
    paths_by_width = {PdfReader(str(path)).pages[0].mediabox.width: path for path in all_paths}
    assert paths_by_width[200] == selected_paths[0]
    assert paths_by_width[300] == pdf_dir / "Work" / "Unique.pdf"

    # Exercise the CLI pipeline's merged-PDF fallback without contacting the tablet or AI.
    monkeypatch.setattr("remarkablesync.config.get_log_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr("remarkablesync.config.load_config", lambda: {"pdf_dir": str(pdf_dir)})
    monkeypatch.setattr("remarkablesync.commands.pipeline.setup_logging", Mock())
    for page in (backup / "PagePDFs").glob("*/*.pdf"):
        page.unlink()

    def export(uuid):
        return run_pipeline(
            backup,
            md_dir,
            skip_backup=True,
            skip_convert=True,
            use_ai_ocr=False,
            embed_images=False,
            notebook_filter=uuid,
        )

    assert export(second) == 0
    assert export(first) == 0
    assert export("unique") == 0
    assert (md_dir / "Work" / "Unique").is_dir()
    notes = {
        uuid: [
            path
            for path in (md_dir / "Work").glob("*/*.md")
            if f"remarkable_id: {uuid}" in path.read_text(encoding="utf-8")
        ]
        for uuid in (first, second)
    }
    assert len(notes[first]) == len(notes[second]) == 1
    assert notes[first][0].parent != notes[second][0].parent
    for stem in (base, f"{base} (aaaaaaaa)"):
        assert (pdf_dir / "Work" / f"{stem}.pdf").read_bytes() == b"Existing PDF"
        assert (md_dir / "Work" / stem / "001 - Page 1.md").read_bytes() == b"Existing note"


def test_notebook_rename_keeps_existing_destinations(tmp_path, monkeypatch):
    backup = tmp_path / "backup"
    _metadata(backup, "work", "Work", folder=True)
    _notebook(backup, "notebook", "Original", 100)
    export, pdf_dir, md_dir = _sync_setup(tmp_path, monkeypatch, backup)

    assert export() == 0
    _metadata(backup, "notebook", "Renamed")
    assert export() == 0
    assert list((pdf_dir / "Work").glob("*.pdf")) == [pdf_dir / "Work" / "Original.pdf"]
    notes = list((md_dir / "Work").glob("*/*.md"))
    assert len(notes) == 1
    assert notes[0].parent.name == "Original"
    assert "Renamed" in notes[0].read_text(encoding="utf-8")


def _sync_setup(tmp_path, monkeypatch, backup):
    pdf_dir = tmp_path / "pdf"
    md_dir = tmp_path / "markdown"
    monkeypatch.setattr("remarkablesync.config.get_log_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr("remarkablesync.config.load_config", lambda: {"pdf_dir": str(pdf_dir)})
    monkeypatch.setattr("remarkablesync.commands.pipeline.setup_logging", Mock())

    def export():
        return run_pipeline(
            backup,
            md_dir,
            skip_backup=True,
            force_export=True,
            use_ai_ocr=False,
            embed_images=False,
        )

    return export, pdf_dir, md_dir


@pytest.mark.parametrize("collision", [False, True])
def test_notebook_move_follows_current_folder(tmp_path, monkeypatch, caplog, collision):
    backup = tmp_path / "backup"
    moving = "aaaaaaaa-moving"
    _metadata(backup, "work", "Work", folder=True)
    _metadata(backup, "home", "Home", folder=True)
    _notebook(backup, moving, "Notes", 100)
    if collision:
        _notebook(backup, "bbbbbbbb-resident", "Notes", 200, parent="home")
    export, pdf_dir, md_dir = _sync_setup(tmp_path, monkeypatch, backup)

    assert export() == 0
    old_pdf = pdf_dir / "Work" / "Notes.pdf"
    old_note = next((md_dir / "Work" / "Notes").glob("*.md"))
    original_pdf = old_pdf.read_bytes()
    original_note = old_note.read_bytes()
    _metadata(backup, moving, "Notes", parent="home")

    assert export() == 0
    leaf = "Notes (aaaaaaaa)" if collision else "Notes"
    new_pdf = pdf_dir / "Home" / f"{leaf}.pdf"
    new_folder = md_dir / "Home" / leaf
    assert PdfReader(str(new_pdf)).pages[0].mediabox.width == 100
    assert f"remarkable_id: {moving}" in next(new_folder.glob("*.md")).read_text(encoding="utf-8")
    assert old_pdf.read_bytes() == original_pdf
    assert old_note.read_bytes() == original_note
    if collision:
        resident_pdf = pdf_dir / "Home" / "Notes.pdf"
        resident_note = next((md_dir / "Home" / "Notes").glob("*.md"))
        assert PdfReader(str(resident_pdf)).pages[0].mediabox.width == 200
        assert "remarkable_id: bbbbbbbb-resident" in resident_note.read_text(encoding="utf-8")

    warnings = [
        record.message
        for record in caplog.records
        if "output path changed for notebook" in record.message
    ]
    assert warnings == [
        f"PDF output path changed for notebook {moving} from {old_pdf} to {new_pdf}",
        f"Markdown output path changed for notebook {moving} from {old_note.parent} to {new_folder}",
    ]
    caplog.clear()
    assert export() == 0
    assert "output path changed for notebook" not in caplog.text


def test_deleted_notebook_releases_plain_name(tmp_path, monkeypatch):
    backup = tmp_path / "backup"
    _metadata(backup, "work", "Work", folder=True)
    _notebook(backup, "aaaaaaaa-deleted", "Notes", 100)
    export, pdf_dir, md_dir = _sync_setup(tmp_path, monkeypatch, backup)
    assert export() == 0
    old_note = next((md_dir / "Work" / "Notes").glob("*.md"))
    original_note = old_note.read_bytes()

    (backup / "Notebooks" / "aaaaaaaa-deleted.metadata").unlink()
    _notebook(backup, "bbbbbbbb-recreated", "Notes", 200)
    assert export() == 0

    assert list((pdf_dir / "Work").glob("*.pdf")) == [pdf_dir / "Work" / "Notes.pdf"]
    assert PdfReader(str(pdf_dir / "Work" / "Notes.pdf")).pages[0].mediabox.width == 200
    assert old_note.read_bytes() == original_note
    assert any(
        "remarkable_id: bbbbbbbb-recreated" in note.read_text(encoding="utf-8")
        for note in old_note.parent.glob("*.md")
    )


def test_incomplete_inventory_preserves_saved_ownership(tmp_path, monkeypatch):
    backup = tmp_path / "backup"
    _metadata(backup, "work", "Work", folder=True)
    _notebook(backup, "aaaaaaaa-existing", "Notes", 100)
    export, pdf_dir, md_dir = _sync_setup(tmp_path, monkeypatch, backup)
    assert export() == 0

    metadata = backup / "Notebooks" / "aaaaaaaa-existing.metadata"
    original = metadata.read_bytes()
    metadata.write_text("invalid JSON", encoding="utf-8")
    _notebook(backup, "bbbbbbbb-new", "Notes", 200)
    assert export() == 0
    metadata.write_bytes(original)

    assert export() == 0
    assert PdfReader(str(pdf_dir / "Work" / "Notes.pdf")).pages[0].mediabox.width == 100
    assert PdfReader(str(pdf_dir / "Work" / "Notes (bbbbbbbb).pdf")).pages[0].mediabox.width == 200
    assert (md_dir / "Work" / "Notes (bbbbbbbb)").is_dir()


def test_later_duplicate_leaves_first_notebook_at_plain_path(tmp_path, monkeypatch):
    backup = tmp_path / "backup"
    _metadata(backup, "work", "Work", folder=True)
    _notebook(backup, "bbbbbbbb-first", "Notes", 100)
    export, pdf_dir, md_dir = _sync_setup(tmp_path, monkeypatch, backup)
    assert export() == 0
    original_pdf = (pdf_dir / "Work" / "Notes.pdf").read_bytes()
    original_note = next((md_dir / "Work" / "Notes").glob("*.md"))

    # The first notebook retains the plain name even when a new UUID sorts before it.
    _notebook(backup, "aaaaaaaa-second", "Notes", 200)
    assert export() == 0

    assert (pdf_dir / "Work" / "Notes.pdf").read_bytes() == original_pdf
    assert "remarkable_id: bbbbbbbb-first" in original_note.read_text(encoding="utf-8")
    assert PdfReader(str(pdf_dir / "Work" / "Notes (aaaaaaaa).pdf")).pages[0].mediabox.width == 200
    new_folder = md_dir / "Work" / "Notes (aaaaaaaa)"
    assert "remarkable_id: aaaaaaaa-second" in next(new_folder.glob("*.md")).read_text(
        encoding="utf-8"
    )


def test_notebook_can_share_markdown_directory_with_tablet_folder(tmp_path, monkeypatch):
    backup = tmp_path / "backup"
    _metadata(backup, "work", "Work", folder=True)
    _notebook(backup, "root", "Work", 100, parent="")
    _notebook(backup, "child", "Notes", 200)
    export, _, md_dir = _sync_setup(tmp_path, monkeypatch, backup)

    assert export() == 0
    work = md_dir / "Work"
    assert "remarkable_id: root" in next(work.glob("*.md")).read_text(encoding="utf-8")
    assert "remarkable_id: child" in next((work / "Notes").glob("*.md")).read_text(encoding="utf-8")


@pytest.mark.parametrize("names", [("Notes", "notes"), ("Café", "Cafe\u0301")])
def test_names_follow_output_filesystem_equivalence(tmp_path, monkeypatch, names):
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / names[0]).touch()
    aliases = (probe / names[1]).exists()

    backup = tmp_path / "backup"
    _metadata(backup, "work", "Work", folder=True)
    _notebook(backup, "aaaaaaaa-first", names[0], 100)
    _notebook(backup, "bbbbbbbb-second", names[1], 200)
    export, pdf_dir, md_dir = _sync_setup(tmp_path, monkeypatch, backup)
    assert export() == 0

    for name, suffix, width in zip(names, ("aaaaaaaa", "bbbbbbbb"), (100, 200), strict=True):
        leaf = f"{name} ({suffix})" if aliases else name
        assert PdfReader(str(pdf_dir / "Work" / f"{leaf}.pdf")).pages[0].mediabox.width == width
        assert (md_dir / "Work" / leaf).is_dir()


@pytest.mark.parametrize("pdf", [True, False], ids=["pdf", "markdown"])
@pytest.mark.parametrize(
    ("names", "aliases"),
    [(("Notes", "notes"), (True, False)), (("Café", "Cafe\u0301"), (False, True))],
    ids=["case", "unicode"],
)
def test_saved_destinations_are_rechecked_for_filesystem_aliases(
    tmp_path, monkeypatch, pdf, names, aliases
):
    backup = tmp_path / "backup"
    output = tmp_path / "output"
    first, second = "aaaaaaaa-first", "bbbbbbbb-second"
    inventory = [
        {"uuid": first, "name": names[0], "folder_path": "Work"},
        {"uuid": second, "name": names[1], "folder_path": "Work"},
    ]
    probe = Mock(return_value=(False, False))
    monkeypatch.setattr("remarkablesync.utils.output_paths._filesystem_aliases", probe)
    original = NotebookOutputPaths(backup, output, inventory, pdf=pdf)
    original.save([first, second])
    assert original[second] == Path("Work") / names[1]

    probe.return_value = aliases
    reloaded = NotebookOutputPaths(backup, output, inventory[::-1], pdf=pdf)
    assert reloaded[first] == original[first]
    assert reloaded[second] == Path("Work") / f"{names[1]} (bbbbbbbb)"
    reloaded.save([second])

    retried = NotebookOutputPaths(backup, output, inventory, pdf=pdf)
    assert retried[first] == reloaded[first]
    assert retried[second] == reloaded[second]


def test_empty_inventory_leaves_path_assignments_intact(tmp_path, monkeypatch):
    backup = tmp_path / "backup"
    _metadata(backup, "work", "Work", folder=True)
    _notebook(backup, "existing", "Notes", 100)
    export, pdf_dir, md_dir = _sync_setup(tmp_path, monkeypatch, backup)
    assert export() == 0
    snapshots = {path: path.read_bytes() for path in (backup / "OutputPaths").glob("*.json")}
    assert len(snapshots) == 2

    for metadata in (backup / "Notebooks").glob("*.metadata"):
        metadata.unlink()
    assert run_conversion(backup, pdf_dir) == (True, {}, [])
    assert run_pipeline(backup, md_dir, skip_backup=True, use_ai_ocr=False) == 0

    assert {path: path.read_bytes() for path in snapshots} == snapshots
