"""Tests for the pipeline orchestration (commands/pipeline.py).

The pipeline function uses late (local) imports inside run_pipeline, so we
patch at the source module level rather than at pipeline module level.
"""

import json
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from remarkablesync.commands import TABLET_UNREACHABLE

pytestmark = pytest.mark.usefixtures("runtime_dir")


def test_background_watch_checks_the_machine_local_process_lock(monkeypatch, tmp_path):
    from click.testing import CliRunner

    import reMarkableSync as entry
    from remarkablesync.commands.watch_command import FileLock
    from remarkablesync.config import get_lock_dir

    backup = tmp_path / "OneDrive" / "backup"
    monkeypatch.setattr(entry, "print_header", lambda: None)
    monkeypatch.setattr(
        "remarkablesync.config.load_config",
        lambda: {"backup_dir": str(backup), "watch_interval": 30},
    )
    detach = MagicMock()
    monkeypatch.setattr(entry, "_detach_watch", detach)
    lock = FileLock(get_lock_dir(backup) / ".remarkable_watch_process.lock")
    assert lock.acquire()
    try:
        result = CliRunner().invoke(entry.cli, ["watch"])
    finally:
        lock.release()

    assert result.exit_code == 0, result.output
    assert "already running" in result.output
    detach.assert_not_called()
    assert not backup.exists()


def test_watch_retries_failed_export_and_passes_pdf_folder(monkeypatch, tmp_path):
    from click.testing import CliRunner

    import reMarkableSync as entry

    config = {
        "backup_dir": str(tmp_path / "backup"),
        "output_dir": str(tmp_path / "out"),
        "pdf_dir": str(tmp_path / "pdf"),
        "watch_interval": 30,
        "sync_actions": ["backup", "pdf", "ocr"],
        "ai_provider": "github",
    }
    monkeypatch.setattr(entry, "print_header", lambda: None)
    monkeypatch.setattr("remarkablesync.config.load_config", lambda: config)
    monkeypatch.setattr("remarkablesync.keyring_store.get_secret", lambda key: "")
    pipeline = MagicMock(side_effect=[1, 0, 0])
    monkeypatch.setattr("remarkablesync.commands.pipeline.run_pipeline", pipeline)

    def watch(**kwargs):
        assert kwargs["pdf_dir"] == tmp_path / "pdf"
        assert [kwargs["run_once"]() for _ in range(3)] == [1, 0, 0]
        return 0

    monkeypatch.setattr("remarkablesync.commands.watch_command.run_watch_command", watch)
    result = CliRunner().invoke(entry.cli, ["watch", "--foreground"])

    assert result.exit_code == 0, result.output
    assert all(not call.kwargs.get("force_export") for call in pipeline.call_args_list)
    assert all(not call.kwargs.get("force_convert") for call in pipeline.call_args_list)
    assert all(call.kwargs["watch"] for call in pipeline.call_args_list)


def test_watch_resumes_only_unfinished_pages_after_disconnect(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from pypdf import PdfWriter

    import reMarkableSync as entry
    from remarkablesync.ai.base_provider import AIRateLimitError
    from remarkablesync.backup import InMemoryCredentialStore, ReMarkableBackup
    from remarkablesync.backup.connection import ReMarkableConnection
    from remarkablesync.commands.pending_watch import PendingWatch
    from remarkablesync.commands.pipeline import run_pipeline
    from tests.mock_connection import MockConnection

    tablet = tmp_path / "tablet"
    xochitl = tablet / "xochitl"
    xochitl.mkdir(parents=True)
    backup_dir = tmp_path / "backup"
    output_dir = tmp_path / "markdown"
    pdf_dir = tmp_path / "pdf"
    folder = "00000000-0000-0000-0000-000000000001"
    work = "00000000-0000-0000-0000-000000000002"
    done = "00000000-0000-0000-0000-000000000003"
    (xochitl / f"{folder}.metadata").write_text(
        json.dumps({"type": "CollectionType", "visibleName": "Folder"}), encoding="utf-8"
    )

    def add_notebook(uuid, name, pages):
        (xochitl / f"{uuid}.metadata").write_text(
            json.dumps({"type": "DocumentType", "visibleName": name, "parent": folder}),
            encoding="utf-8",
        )
        (xochitl / f"{uuid}.content").write_text(json.dumps({"pages": pages}), encoding="utf-8")
        (xochitl / uuid).mkdir()
        for page in pages:
            (xochitl / uuid / f"{page}.rm").write_bytes(
                b"reMarkable .lines file, version=6          "
            )

    add_notebook(work, "Work", ["first", "second", "third"])
    add_notebook(done, "Done", ["complete"])
    online = MockConnection(fixture_dir=tablet)
    session = MagicMock()
    session.connect.return_value = False
    session.tablet_unreachable = True
    offline = ReMarkableConnection(
        password="test", ssh_session=session, credential_store=InMemoryCredentialStore()
    )
    connection = online

    def create_backup(*args, **kwargs):
        return ReMarkableBackup(*args, connection=connection, **kwargs)

    rendered = Counter()

    def render(source, target):
        rendered[source.stem] += 1
        if source.stem == "second" and rendered["second"] == 1:
            return False
        writer = PdfWriter()
        width = 96 if source.read_bytes().endswith(b"different rendering") else 72
        writer.add_blank_page(width=width, height=72)
        with target.open("wb") as stream:
            writer.write(stream)
        return True

    transcribed = Counter()

    def transcribe(images, context):
        transcribed[context] += 1
        if context == "Work (page 2)" and transcribed[context] == 1:
            raise AIRateLimitError("Test rate limit")
        return ""

    provider = MagicMock()
    provider.transcribe_handwriting.side_effect = transcribe
    monkeypatch.setattr("remarkablesync.commands.pipeline.ReMarkableBackup", create_backup)
    config = {
        "backup_dir": str(backup_dir),
        "output_dir": str(output_dir),
        "pdf_dir": str(pdf_dir),
        "watch_interval": 30,
        "sync_actions": ["backup", "pdf", "ocr"],
        "ai_provider": "github",
        "embed_images": False,
    }
    monkeypatch.setattr(entry, "print_header", lambda: None)
    monkeypatch.setattr("remarkablesync.config.load_config", lambda: config)
    monkeypatch.setattr("remarkablesync.keyring_store.get_secret", lambda key: "")
    monkeypatch.setattr(
        "remarkablesync.commands.watch_command.run_watch_command",
        lambda **kwargs: kwargs["run_once"](),
    )
    monkeypatch.setattr("remarkablesync.hybrid_converter.convert_v6_file_with_rmc", render)
    monkeypatch.setattr("remarkablesync.ai.get_provider", lambda *args, **kwargs: provider)

    def cycle():
        result = CliRunner().invoke(entry.cli, ["watch", "--foreground"])
        assert result.exception is None or isinstance(result.exception, SystemExit), result.output
        return result.exit_code

    assert cycle() == 1
    assert rendered == {"first": 1, "second": 1, "third": 1, "complete": 1}
    assert transcribed == {"Done (page 1)": 1}

    for stage in ("notebooks", "pdf_pages", "pdfs", "md"):
        manifest_name = f"updated_{stage}.txt"
        assert (backup_dir / manifest_name).is_file()
        assert not (backup_dir.parent / manifest_name).exists()

    pending_path = backup_dir / "pending.json"
    pending_before_offline = pending_path.read_bytes()
    connection = offline
    assert cycle() == TABLET_UNREACHABLE
    assert run_pipeline(backup_dir, output_dir) == 1
    assert pending_path.read_bytes() == pending_before_offline
    assert transcribed == {"Done (page 1)": 1}

    connection = online
    assert cycle() == 1
    assert rendered == {"first": 1, "second": 2, "third": 1, "complete": 1}
    assert transcribed == {"Done (page 1)": 1, "Work (page 1)": 1, "Work (page 2)": 1}

    assert cycle() == 0
    assert cycle() == 0
    assert rendered == {"first": 1, "second": 2, "third": 1, "complete": 1}
    assert transcribed == {
        "Done (page 1)": 1,
        "Work (page 1)": 1,
        "Work (page 2)": 2,
        "Work (page 3)": 1,
    }
    assert sorted(path.name[:3] for path in (output_dir / "Folder" / "Work").glob("*.md")) == [
        "001",
        "002",
        "003",
    ]
    assert (pdf_dir / "Folder" / "Work.pdf").is_file()
    assert all(not entries for entries in json.loads(pending_path.read_text()).values())

    # The source changed, but rendering still produces the same PDF bytes.
    merged_pdf = pdf_dir / "Folder" / "Work.pdf"
    original_pdf = merged_pdf.read_bytes()
    source = xochitl / work / "first.rm"
    source.write_bytes(source.read_bytes() + b"changed source")
    assert cycle() == 0
    assert rendered["first"] == 2
    assert merged_pdf.read_bytes() == original_pdf
    assert transcribed["Work (page 1)"] == 1
    assert all(not entries for entries in json.loads(pending_path.read_text()).values())

    # A newly written PDF still needs OCR if checkpointing was interrupted after merging.
    source.write_bytes(source.read_bytes() + b"different rendering")
    with patch.object(PendingWatch, "finish_pdf", side_effect=OSError("interrupted checkpoint")):
        assert cycle() == 1
    assert merged_pdf.read_bytes() != original_pdf
    assert transcribed["Work (page 1)"] == 1

    assert cycle() == 0
    assert rendered["first"] == 3
    assert transcribed["Work (page 1)"] == 2
    assert all(not entries for entries in json.loads(pending_path.read_text()).values())


@pytest.mark.parametrize("force_flag", ["force_convert", "force_export"])
def test_watch_rejects_forced_reprocessing_before_backup(tmp_path, force_flag):
    from remarkablesync.commands.pipeline import run_pipeline

    with (
        patch("remarkablesync.config.load_config", return_value={"pdf_dir": str(tmp_path / "pdf")}),
        patch("remarkablesync.commands.pipeline.ReMarkableBackup") as backup,
    ):
        backup.return_value.run_backup.return_value = (True, set(), {})
        with pytest.raises(
            ValueError, match="Watch mode requires incremental conversion and export"
        ):
            run_pipeline(
                tmp_path / "backup", tmp_path / "markdown", watch=True, **{force_flag: True}
            )

    backup.assert_not_called()


class TestRunPipeline:
    """Test pipeline orchestration logic with all external calls mocked."""

    def _run(self, tmp_path, **kwargs):
        """Helper to invoke run_pipeline with defaults."""
        from remarkablesync.commands.pipeline import run_pipeline

        defaults = {
            "backup_dir": tmp_path / "backup",
            "output_dir": tmp_path / "output",
            "password": "test",
            "log_level": "NONE",
            "skip_backup": True,
            "skip_convert": True,
            "ai_provider": "",
            "use_ai_ocr": False,
        }
        defaults.update(kwargs)
        defaults["backup_dir"].mkdir(parents=True, exist_ok=True)
        defaults["output_dir"].mkdir(parents=True, exist_ok=True)
        return run_pipeline(**defaults)

    def test_conversion_failure_stops_before_ai_and_markdown(self, tmp_path, capsys):
        with (
            patch(
                "remarkablesync.config.load_config", return_value={"pdf_dir": str(tmp_path / "pdf")}
            ),
            patch("remarkablesync.commands.pipeline.run_conversion", return_value=(False, {}, [])),
            patch("remarkablesync.ai.get_provider") as provider,
            patch("remarkablesync.pdf_md_converter.MarkdownExporter") as exporter,
        ):
            assert self._run(tmp_path, skip_convert=False) == 1
        provider.assert_not_called()
        exporter.assert_not_called()
        assert "PDF conversion failed" in capsys.readouterr().out

    def test_unavailable_requested_ai_provider_is_an_error(self, tmp_path):
        provider = MagicMock()
        provider.is_available.return_value = False
        with (
            patch(
                "remarkablesync.config.load_config", return_value={"pdf_dir": str(tmp_path / "pdf")}
            ),
            patch("remarkablesync.ai.get_provider", return_value=provider),
        ):
            assert self._run(tmp_path, use_ai_ocr=True, ai_provider="github") == 1

    @patch("remarkablesync.config.load_config")
    @patch("remarkablesync.hybrid_converter.find_notebooks", return_value=[])
    @patch(
        "remarkablesync.hybrid_converter.organize_notebooks_by_structure",
        return_value={"documents_to_convert": []},
    )
    def test_no_notebooks_returns_zero(self, mock_org, mock_find, mock_config, tmp_path):
        mock_config.return_value = {"pdf_dir": str(tmp_path / "pdf"), "folders": []}
        (tmp_path / "pdf").mkdir()
        result = self._run(tmp_path)
        assert result == 0

    @patch("remarkablesync.config.load_config")
    def test_missing_pdf_dir_returns_error(self, mock_config, tmp_path):
        mock_config.return_value = {"pdf_dir": "", "folders": []}
        result = self._run(tmp_path)
        assert result == 1

    @patch("remarkablesync.config.load_config")
    @patch("remarkablesync.commands.pipeline.ReMarkableBackup")
    def test_backup_failure_returns_error(self, mock_backup_cls, mock_config, tmp_path):
        mock_config.return_value = {"pdf_dir": str(tmp_path / "pdf"), "folders": []}
        (tmp_path / "pdf").mkdir()

        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (False, set(), {})
        mock_backup_cls.return_value = mock_backup

        result = self._run(tmp_path, skip_backup=False)
        assert result == 1

    @patch("remarkablesync.config.load_config")
    @patch("remarkablesync.commands.pipeline.ReMarkableBackup")
    @patch("remarkablesync.commands.pipeline.run_conversion")
    @patch("remarkablesync.hybrid_converter.find_notebooks", return_value=[])
    @patch(
        "remarkablesync.hybrid_converter.organize_notebooks_by_structure",
        return_value={"documents_to_convert": []},
    )
    def test_successful_backup_proceeds(
        self, mock_org, mock_find, mock_convert, mock_backup_cls, mock_config, tmp_path
    ):
        mock_config.return_value = {"pdf_dir": str(tmp_path / "pdf"), "folders": []}
        (tmp_path / "pdf").mkdir()

        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (True, {"uuid-1"}, {})
        mock_backup_cls.return_value = mock_backup

        mock_convert.return_value = (True, {"uuid-1": []}, [])

        result = self._run(tmp_path, skip_backup=False, skip_convert=False)
        assert result == 0

    @patch("remarkablesync.config.load_config")
    @patch("remarkablesync.hybrid_converter.find_notebooks")
    @patch("remarkablesync.hybrid_converter.organize_notebooks_by_structure")
    @patch("remarkablesync.pdf_md_converter.MarkdownExporter")
    def test_export_called_with_notebooks(
        self, mock_exporter_cls, mock_org, mock_find, mock_config, tmp_path
    ):
        mock_config.return_value = {
            "pdf_dir": str(tmp_path / "pdf"),
            "folders": [],
            "inline_images": True,
            "attachment_folder": "My Art",
        }
        (tmp_path / "pdf").mkdir()

        notebooks = [{"uuid": "nb-1", "name": "Note 1", "type": "DocumentType", "folder_path": ""}]
        mock_find.return_value = notebooks
        mock_org.return_value = {"documents_to_convert": notebooks}

        mock_exporter = MagicMock()
        mock_exporter.export_all.return_value = (1, 0, [])
        mock_exporter.failed_pages = 0
        mock_exporter_cls.return_value = mock_exporter

        result = self._run(tmp_path, force_export=True)
        assert result == 0
        mock_exporter.export_all.assert_called_once()
        assert mock_exporter_cls.call_args.kwargs["inline_images"] is True
        assert mock_exporter_cls.call_args.kwargs["attachment_folder"] == "My Art"

    @patch("remarkablesync.config.load_config")
    @patch("remarkablesync.hybrid_converter.find_notebooks")
    @patch("remarkablesync.hybrid_converter.organize_notebooks_by_structure")
    @patch("remarkablesync.pdf_md_converter.MarkdownExporter")
    def test_folder_filter_applied(
        self, mock_exporter_cls, mock_org, mock_find, mock_config, tmp_path
    ):
        mock_config.return_value = {"pdf_dir": str(tmp_path / "pdf"), "folders": ["Work"]}
        (tmp_path / "pdf").mkdir()

        notebooks = [
            {"uuid": "nb-1", "name": "Work Note", "type": "DocumentType", "folder_path": "Work"},
            {
                "uuid": "nb-2",
                "name": "Personal Note",
                "type": "DocumentType",
                "folder_path": "Personal",
            },
        ]
        mock_find.return_value = notebooks
        mock_org.return_value = {"documents_to_convert": notebooks}

        mock_exporter = MagicMock()
        mock_exporter.export_all.return_value = (1, 0, [])
        mock_exporter.failed_pages = 0
        mock_exporter_cls.return_value = mock_exporter

        result = self._run(tmp_path, force_export=True)
        assert result == 0
        # Only the Work notebook should be passed to export
        call_args = mock_exporter.export_all.call_args
        exported_notebooks = (
            call_args.kwargs.get("notebooks") or call_args[1].get("notebooks") or call_args[0][0]
        )
        assert len(exported_notebooks) == 1
        assert exported_notebooks[0]["name"] == "Work Note"

    @patch("remarkablesync.config.load_config")
    @patch("remarkablesync.hybrid_converter.find_notebooks")
    @patch("remarkablesync.hybrid_converter.organize_notebooks_by_structure")
    @patch("remarkablesync.pdf_md_converter.MarkdownExporter")
    def test_notebook_filter_by_name(
        self, mock_exporter_cls, mock_org, mock_find, mock_config, tmp_path
    ):
        mock_config.return_value = {"pdf_dir": str(tmp_path / "pdf"), "folders": []}
        (tmp_path / "pdf").mkdir()

        notebooks = [
            {"uuid": "nb-1", "name": "Target", "type": "DocumentType", "folder_path": ""},
            {"uuid": "nb-2", "name": "Other", "type": "DocumentType", "folder_path": ""},
        ]
        mock_find.return_value = notebooks
        mock_org.return_value = {"documents_to_convert": notebooks}

        mock_exporter = MagicMock()
        mock_exporter.export_all.return_value = (1, 0, [])
        mock_exporter.failed_pages = 0
        mock_exporter_cls.return_value = mock_exporter

        result = self._run(tmp_path, notebook_filter="Target", force_export=True)
        assert result == 0

    @patch("remarkablesync.config.load_config")
    @patch("remarkablesync.hybrid_converter.find_notebooks")
    @patch("remarkablesync.hybrid_converter.organize_notebooks_by_structure")
    def test_notebook_filter_not_found_returns_error(
        self, mock_org, mock_find, mock_config, tmp_path
    ):
        mock_config.return_value = {"pdf_dir": str(tmp_path / "pdf"), "folders": []}
        (tmp_path / "pdf").mkdir()

        notebooks = [
            {"uuid": "nb-1", "name": "Only Note", "type": "DocumentType", "folder_path": ""},
        ]
        mock_find.return_value = notebooks
        mock_org.return_value = {"documents_to_convert": notebooks}

        result = self._run(tmp_path, notebook_filter="Nonexistent", force_export=True)
        assert result == 1


@pytest.mark.parametrize(
    "contents",
    [
        "",
        '{"pdf":',
        "null",
        "[]",
        '{"pdf": []}',
        '{"pdf": {"notebook": [1]}}',
        '{"markdown": null}',
        '{"markdown": {"notebook": {"order": ["page"], "pages": "page"}}}',
        '{"markdown": {"notebook": {"order": [], "pages": ["page"]}}}',
        '{"pdf": {"notebook": ["page"]}, "rendered": {"notebook": false}}',
    ],
)
def test_watch_cycle_recovers_invalid_pending_state(tmp_path, monkeypatch, capsys, contents):
    from remarkablesync.commands.pipeline import run_pipeline

    backup = tmp_path / "backup"
    backup.mkdir()
    journal = backup / "pending.json"
    journal.write_text(contents, encoding="utf-8")

    monkeypatch.setattr(
        "remarkablesync.config.load_config", lambda: {"pdf_dir": str(tmp_path / "pdf")}
    )
    backup_tool = MagicMock()
    backup_tool.run_backup.return_value = (True, set(), {})
    monkeypatch.setattr(
        "remarkablesync.commands.pipeline.ReMarkableBackup", lambda *a, **kw: backup_tool
    )

    assert run_pipeline(backup, tmp_path / "markdown", watch=True) == 0
    backup_tool.run_backup.assert_called_once()
    assert "Could not load pending watch state" in capsys.readouterr().err
    assert journal.with_suffix(".json.corrupt").read_text(encoding="utf-8") == contents
    assert not journal.exists()


def test_watch_keeps_pending_work_when_inventory_scan_fails(tmp_path, monkeypatch):
    from remarkablesync.commands.pending_watch import PendingWatch
    from remarkablesync.commands.pipeline import run_pipeline

    backup = tmp_path / "backup"
    notebooks_dir = backup / "Notebooks"
    notebooks_dir.mkdir(parents=True)
    pending = PendingWatch(backup)
    pending.pdf["pdf-notebook"] = ["page"]
    pending.markdown["md-notebook"] = {"order": ["page"], "pages": ["page"]}
    pending.rendered["pdf-notebook"] = ["page"]
    pending.merge_baselines["pdf-notebook"] = ""
    pending.save()
    snapshot = pending.path.read_bytes()
    original_iterdir = Path.iterdir

    def iterdir(path):
        if path == notebooks_dir:
            raise PermissionError("cannot list notebooks")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(
        "remarkablesync.config.load_config", lambda: {"pdf_dir": str(tmp_path / "pdf")}
    )

    result = run_pipeline(backup, tmp_path / "markdown", skip_backup=True, watch=True)

    assert pending.path.read_bytes() == snapshot
    assert result == 1


def test_watch_drops_pending_work_for_excluded_notebooks(tmp_path, monkeypatch):
    from remarkablesync.commands.pipeline import run_pipeline

    backup = tmp_path / "backup"
    backup.mkdir()
    journal = backup / "pending.json"
    journal.write_text(
        json.dumps(
            {
                "pdf": {"excluded-pdf": ["page"]},
                "markdown": {"excluded-md": {"order": ["page"], "pages": ["page"]}},
                "rendered": {"excluded-pdf": ["page"]},
                "merge_baselines": {"excluded-pdf": ""},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "remarkablesync.config.load_config",
        lambda: {"pdf_dir": str(tmp_path / "pdf"), "folders": ["Keep"]},
    )
    monkeypatch.setattr("remarkablesync.hybrid_converter.find_notebooks", lambda root: [])
    monkeypatch.setattr(
        "remarkablesync.hybrid_converter.organize_notebooks_by_structure",
        lambda items, root: {
            "documents_to_convert": [
                {"uuid": uuid, "folder_path": "Excluded"}
                for uuid in ("excluded-pdf", "excluded-md")
            ]
        },
    )
    with (
        patch("remarkablesync.commands.pipeline.run_conversion") as convert,
        patch("remarkablesync.ai.get_provider") as provider,
    ):
        assert run_pipeline(backup, tmp_path / "markdown", skip_backup=True, watch=True) == 0

    assert json.loads(journal.read_text(encoding="utf-8")) == {
        "pdf": {},
        "markdown": {},
        "rendered": {},
        "merge_baselines": {},
    }
    convert.assert_not_called()
    provider.assert_not_called()
