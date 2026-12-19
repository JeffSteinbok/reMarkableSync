"""Tests for CLI command entry-point modules.

Covers backup_command, convert_command, sync_command, and watch_command.
All I/O-heavy dependencies (SSH connections, file system writes, tablet
communication) are mocked.
"""

import json
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

import pytest
from click.testing import CliRunner

pytestmark = pytest.mark.usefixtures("runtime_dir")


@pytest.mark.parametrize(
    ("args", "backup_module"),
    [
        (["backup", "--force"], "remarkablesync.commands.backup_command"),
        (["sync", "--force-backup"], "remarkablesync.commands.sync_command"),
        (
            ["md", "--with-backup", "--force-backup", "--no-ai-ocr"],
            "remarkablesync.commands.pipeline",
        ),
    ],
)
def test_cli_passes_force_and_verify_to_backup(args, backup_module, monkeypatch, tmp_path):
    import reMarkableSync as entry

    monkeypatch.setattr(entry, "print_header", lambda: None)
    monkeypatch.setattr(entry, "check_config_compatibility", lambda: True)
    monkeypatch.setattr(
        "remarkablesync.config.load_config",
        lambda: {"pdf_dir": str(tmp_path / "pdf"), "output_dir": str(tmp_path)},
    )
    with patch(f"{backup_module}.ReMarkableBackup") as backup:
        backup.return_value.run_backup.return_value = (False, set(), {})
        result = CliRunner().invoke(entry.cli, [*args, "--verify", "-d", str(tmp_path / "backup")])

    assert result.exit_code == 1, result.output
    assert backup.return_value.run_backup.call_args.kwargs["force"] is True
    assert backup.return_value.run_backup.call_args.kwargs["verify"] is True


@pytest.mark.parametrize(
    ("args", "enabled"),
    [
        ([], True),
        (["--ai-ocr"], True),
        (["--use-ai-ocr"], True),
        (["--no-ai-ocr"], False),
        (["--inline-images"], True),
    ],
)
def test_md_ai_ocr_cli_toggle(args, enabled, monkeypatch, tmp_path):
    import reMarkableSync as entry

    monkeypatch.setattr(entry, "print_header", lambda: None)
    monkeypatch.setattr(entry, "check_config_compatibility", lambda: True)
    monkeypatch.setattr(
        "remarkablesync.config.load_config",
        lambda: {"ai_provider": "github", "output_dir": str(tmp_path)},
    )
    with (
        patch("remarkablesync.commands.pipeline.run_pipeline", return_value=0) as pipeline,
        patch("remarkablesync.keyring_store.get_secret", return_value="test-key") as get_secret,
    ):
        result = CliRunner().invoke(entry.cli, ["md", *args])

    assert result.exit_code == 0, result.output
    assert pipeline.call_args.kwargs["use_ai_ocr"] is enabled
    assert get_secret.called is enabled
    assert pipeline.call_args.kwargs["inline_images"] is (
        True if "--inline-images" in args else None
    )


@pytest.mark.parametrize("command", ["backup", "sync"])
@pytest.mark.parametrize(
    ("mode", "flags", "wifi", "cloud", "wifi_host"),
    [
        ("wifi", [], True, False, "saved-tablet"),
        ("cloud", [], False, True, "saved-tablet"),
        ("cloud", ["--wifi", "--wifi-host", ""], True, False, ""),
        ("wifi", ["--cloud"], False, True, "saved-tablet"),
        ("cloud", ["--host", "usb-tablet"], False, False, "saved-tablet"),
    ],
)
def test_backup_cli_config_defaults(
    command, mode, flags, wifi, cloud, wifi_host, monkeypatch, tmp_path
):
    import reMarkableSync as entry
    from remarkablesync.config import MIN_CONFIG_VERSION

    monkeypatch.setattr(entry, "print_header", lambda: None)
    config_path = _write_config(
        tmp_path,
        config_version=MIN_CONFIG_VERSION,
        connection_mode=mode,
        wifi_host="saved-tablet",
        pre_sync_command="echo pre",
        post_sync_command="echo post",
    )
    monkeypatch.setattr("remarkablesync.config.get_config_path", lambda: config_path)
    args = [command, *flags]
    expected_dir = tmp_path / "backup"
    if flags:
        expected_dir = tmp_path / "explicit"
        args.extend(["-d", str(expected_dir)])

    with patch(f"remarkablesync.commands.{command}_command.ReMarkableBackup") as backup:
        backup.return_value.run_backup.return_value = (True, set(), {})
        result = CliRunner().invoke(entry.cli, args)

    assert result.exit_code == 0, result.output
    assert backup.call_args.args == (expected_dir,)
    assert backup.call_args.kwargs["host"] == (
        "usb-tablet" if "--host" in flags else entry.USB_HOST
    )
    assert backup.call_args.kwargs["use_wifi"] is wifi
    assert backup.call_args.kwargs["use_cloud"] is cloud
    assert backup.call_args.kwargs["wifi_host"] == wifi_host
    assert backup.call_args.kwargs["pre_sync_command"] == "echo pre"
    assert backup.call_args.kwargs["post_sync_command"] == "echo post"


@pytest.mark.parametrize("command", ["sync", "md"])
def test_cli_distinguishes_missing_and_outdated_config(command, monkeypatch, tmp_path):
    import reMarkableSync as entry

    monkeypatch.setattr(entry, "print_header", lambda: None)
    config_path = tmp_path / "config.json"
    monkeypatch.setattr("remarkablesync.config.get_config_path", lambda: config_path)

    result = CliRunner().invoke(entry.cli, [command])
    assert result.exit_code == 1
    assert "No configuration found" in result.output
    assert "reMarkableSync config" in result.output

    _write_config(tmp_path, config_version="0.0.0")
    result = CliRunner().invoke(entry.cli, [command])
    assert result.exit_code == 1
    assert "Your configuration (v0.0.0) is outdated" in result.output
    assert "reMarkableSync config" in result.output


def test_md_requires_output_directory_but_accepts_explicit_dot(monkeypatch, tmp_path):
    import reMarkableSync as entry
    from remarkablesync.config import MIN_CONFIG_VERSION

    monkeypatch.setattr(entry, "print_header", lambda: None)
    config_path = _write_config(tmp_path, config_version=MIN_CONFIG_VERSION)
    monkeypatch.setattr("remarkablesync.config.get_config_path", lambda: config_path)

    with patch("remarkablesync.commands.pipeline.run_pipeline", return_value=0) as pipeline:
        result = CliRunner().invoke(entry.cli, ["md", "--no-ai-ocr"])
        assert result.exit_code == 1
        assert "No output directory specified" in result.output
        assert "reMarkableSync config" in result.output
        pipeline.assert_not_called()

        result = CliRunner().invoke(entry.cli, ["md", "--no-ai-ocr", "-V", "."])
        assert result.exit_code == 0, result.output
        assert pipeline.call_args.kwargs["output_dir"] == Path(".")


def test_pdf_cli_prefers_saved_paths_over_local_default(monkeypatch, tmp_path):
    import reMarkableSync as entry

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(entry, "print_header", lambda: None)
    config_path = _write_config(tmp_path)
    monkeypatch.setattr("remarkablesync.config.get_config_path", lambda: config_path)
    Path("remarkable_backup").mkdir()

    with patch(
        "remarkablesync.commands.convert_command.run_conversion", return_value=(True, {}, [])
    ) as convert:
        result = CliRunner().invoke(entry.cli, ["pdf"])
        assert result.exit_code == 0, result.output
        assert convert.call_args.kwargs["backup_dir"] == tmp_path / "backup"
        assert convert.call_args.kwargs["output_dir"] == tmp_path / "pdf"

        result = CliRunner().invoke(entry.cli, ["pdf", "-d", "remarkable_backup", "-o", "explicit"])
        assert result.exit_code == 0, result.output
        assert convert.call_args.kwargs["backup_dir"] == Path("remarkable_backup")
        assert convert.call_args.kwargs["output_dir"] == Path("explicit")


@pytest.mark.parametrize(
    ("command", "override", "handler"),
    [
        ("pdf", "-o", "remarkablesync.commands.convert_command.run_conversion"),
        ("md", "-V", "remarkablesync.commands.pipeline.run_pipeline"),
    ],
)
@pytest.mark.parametrize("explicit", [False, True])
def test_cli_resolves_saved_output_paths(
    command, override, handler, explicit, monkeypatch, tmp_path
):
    import reMarkableSync as entry
    from remarkablesync.config import MIN_CONFIG_VERSION

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(entry, "print_header", lambda: None)
    config_path = _write_config(
        tmp_path,
        config_version=MIN_CONFIG_VERSION,
        pdf_dir="~/exports",
        output_dir="~/exports",
    )
    monkeypatch.setattr("remarkablesync.config.get_config_path", lambda: config_path)
    args = [command]
    if command == "md":
        args.append("--no-ai-ocr")
    if explicit:
        args.extend([override, "."])

    with patch(handler, return_value=(True, {}, []) if command == "pdf" else 0) as run:
        result = CliRunner().invoke(entry.cli, args)

    assert result.exit_code == 0, result.output
    assert run.call_args.kwargs["output_dir"] == (Path(".") if explicit else home / "exports")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_config(tmp_path: Path, **overrides) -> Path:
    """Write a minimal config.json and return its path."""
    cfg = {
        "connection_mode": "usb",
        "wifi_host": "",
        "password": "",
        "backup_dir": str(tmp_path / "backup"),
        "pdf_dir": str(tmp_path / "pdf"),
        "folders": [],
        "sync_actions": ["backup", "pdf"],
        "output_dir": "",
        "embed_images": False,
        "ai_provider": "github",
        "ai_model": "",
        "pre_sync_command": "",
        "post_sync_command": "",
    }
    cfg.update(overrides)
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path


# ---------------------------------------------------------------------------
# backup_command
# ---------------------------------------------------------------------------


class TestRunBackupCommand:
    """Tests for backup_command.run_backup_command()."""

    def _run(self, tmp_path, **kwargs):
        from remarkablesync.commands.backup_command import run_backup_command

        defaults = {
            "backup_dir": tmp_path / "backup",
            "password": None,
            "log_level": "WRN",
            "skip_templates": False,
            "force": False,
        }
        defaults.update(kwargs)
        defaults["backup_dir"].mkdir(parents=True, exist_ok=True)
        return run_backup_command(**defaults)

    @patch("remarkablesync.commands.backup_command.ReMarkableBackup")
    def test_successful_backup_returns_zero(self, mock_backup_cls, tmp_path):
        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (True, set(), {})
        mock_backup.files_dir = tmp_path / "backup" / "Notebooks"
        mock_backup.templates_dir = tmp_path / "backup" / "Templates"
        mock_backup_cls.return_value = mock_backup

        result = self._run(tmp_path)
        assert result == 0

    @patch("remarkablesync.commands.backup_command.ReMarkableBackup")
    def test_failed_backup_returns_one(self, mock_backup_cls, tmp_path):
        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (False, set(), {})
        mock_backup_cls.return_value = mock_backup

        result = self._run(tmp_path)
        assert result == 1

    @patch("remarkablesync.commands.backup_command.ReMarkableBackup")
    def test_keyboard_interrupt_returns_130(self, mock_backup_cls, tmp_path):
        mock_backup = MagicMock()
        mock_backup.run_backup.side_effect = KeyboardInterrupt
        mock_backup_cls.return_value = mock_backup

        result = self._run(tmp_path)
        assert result == 130

    @patch("remarkablesync.commands.backup_command.ReMarkableBackup")
    def test_unexpected_exception_returns_one(self, mock_backup_cls, tmp_path):
        mock_backup = MagicMock()
        mock_backup.run_backup.side_effect = RuntimeError("Connection refused")
        mock_backup_cls.return_value = mock_backup

        result = self._run(tmp_path)
        assert result == 1

    @patch("remarkablesync.commands.backup_command.ReMarkableBackup")
    def test_skip_templates_flag_passed(self, mock_backup_cls, tmp_path):
        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (True, set(), {})
        mock_backup.files_dir = tmp_path / "backup" / "Notebooks"
        mock_backup.templates_dir = tmp_path / "backup" / "Templates"
        mock_backup_cls.return_value = mock_backup

        self._run(tmp_path, skip_templates=True)

        call_kwargs = mock_backup.run_backup.call_args.kwargs
        assert call_kwargs.get("backup_templates") is False

    @patch("remarkablesync.commands.backup_command.ReMarkableBackup")
    def test_wifi_mode_reported(self, mock_backup_cls, tmp_path, capsys):
        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (True, set(), {})
        mock_backup.files_dir = tmp_path / "backup" / "Notebooks"
        mock_backup.templates_dir = tmp_path / "backup" / "Templates"
        mock_backup_cls.return_value = mock_backup

        self._run(tmp_path, use_wifi=True, wifi_host="192.168.1.100")
        captured = capsys.readouterr()
        assert "Wi-Fi" in captured.out


# ---------------------------------------------------------------------------
# convert_command
# ---------------------------------------------------------------------------


class TestRunConvertCommand:
    """Tests for convert_command.run_convert_command()."""

    def _run(self, tmp_path, **kwargs):
        from remarkablesync.commands.convert_command import run_convert_command

        backup_dir = tmp_path / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        output_dir = tmp_path / "pdf"
        output_dir.mkdir(parents=True, exist_ok=True)

        defaults = {
            "backup_dir": backup_dir,
            "output_dir": output_dir,
            "log_level": "WRN",
            "force_all": False,
            "sample": None,
            "notebook": None,
        }
        defaults.update(kwargs)
        return run_convert_command(**defaults)

    def test_missing_backup_dir_returns_one(self, tmp_path):
        from remarkablesync.commands.convert_command import run_convert_command

        result = run_convert_command(
            backup_dir=tmp_path / "no_such_dir",
            output_dir=tmp_path / "pdf",
            log_level="WRN",
            force_all=False,
            sample=None,
            notebook=None,
        )
        assert result == 1

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_successful_conversion_returns_zero(self, mock_convert, tmp_path):
        mock_convert.return_value = (True, {}, [])
        result = self._run(tmp_path)
        assert result == 0

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_failed_conversion_returns_one(self, mock_convert, tmp_path):
        mock_convert.return_value = (False, {}, [])
        result = self._run(tmp_path)
        assert result == 1

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_keyboard_interrupt_returns_130(self, mock_convert, tmp_path):
        mock_convert.side_effect = KeyboardInterrupt
        result = self._run(tmp_path)
        assert result == 130

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_exception_returns_one(self, mock_convert, tmp_path):
        mock_convert.side_effect = RuntimeError("Boom")
        result = self._run(tmp_path)
        assert result == 1

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_sample_passed_to_run_conversion(self, mock_convert, tmp_path):
        mock_convert.return_value = (True, {}, [])
        self._run(tmp_path, sample=3)
        call_kwargs = mock_convert.call_args.kwargs
        assert call_kwargs.get("sample") == 3

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_notebook_filter_passed(self, mock_convert, tmp_path):
        mock_convert.return_value = (True, {}, [])
        self._run(tmp_path, notebook="My Notes")
        call_kwargs = mock_convert.call_args.kwargs
        assert call_kwargs.get("notebook_filter") == "My Notes"

    def test_no_output_dir_and_no_config_returns_one(self, tmp_path):
        from remarkablesync.commands.convert_command import run_convert_command

        backup_dir = tmp_path / "backup"
        backup_dir.mkdir(parents=True)

        with patch("remarkablesync.config.load_config", return_value={"pdf_dir": ""}):
            result = run_convert_command(
                backup_dir=backup_dir,
                output_dir=None,
                log_level="WRN",
                force_all=False,
                sample=None,
                notebook=None,
            )
        assert result == 1

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_uses_configured_backup_dir_when_cli_option_omitted(
        self, mock_convert, tmp_path, monkeypatch
    ):
        from remarkablesync.commands.convert_command import run_convert_command

        monkeypatch.chdir(tmp_path)

        mock_convert.return_value = (True, {}, [])
        configured_backup = tmp_path / "configured_backup"
        configured_backup.mkdir(parents=True)
        (tmp_path / "remarkable_backup").mkdir()
        output_dir = tmp_path / "pdf"
        output_dir.mkdir(parents=True)

        with patch(
            "remarkablesync.config.load_config", return_value={"backup_dir": str(configured_backup)}
        ):
            result = run_convert_command(
                backup_dir=None,
                output_dir=output_dir,
                log_level="WRN",
                force_all=False,
                sample=None,
                notebook=None,
            )

        assert result == 0
        assert mock_convert.call_args.kwargs["backup_dir"] == configured_backup

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_creates_configured_backup_dir_when_cli_option_omitted(
        self, mock_convert, tmp_path, monkeypatch
    ):
        from remarkablesync.commands.convert_command import run_convert_command

        monkeypatch.chdir(tmp_path)

        mock_convert.return_value = (True, {}, [])
        configured_backup = tmp_path / "configured_backup"
        output_dir = tmp_path / "pdf"
        output_dir.mkdir(parents=True)

        with patch(
            "remarkablesync.config.load_config", return_value={"backup_dir": str(configured_backup)}
        ):
            result = run_convert_command(
                backup_dir=None,
                output_dir=output_dir,
                log_level="WRN",
                force_all=False,
                sample=None,
                notebook=None,
            )

        assert result == 0
        assert configured_backup.exists()
        assert configured_backup.is_dir()
        assert mock_convert.call_args.kwargs["backup_dir"] == configured_backup

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_explicit_default_backup_dir_does_not_fall_back_to_config(
        self, mock_convert, tmp_path, monkeypatch
    ):
        from remarkablesync.commands.convert_command import run_convert_command

        mock_convert.return_value = (True, {}, [])
        configured_backup = tmp_path / "configured_backup"
        configured_backup.mkdir(parents=True)
        output_dir = tmp_path / "pdf"
        output_dir.mkdir(parents=True)
        monkeypatch.chdir(tmp_path)

        with patch(
            "remarkablesync.config.load_config", return_value={"backup_dir": str(configured_backup)}
        ):
            result = run_convert_command(
                backup_dir=tmp_path / "remarkable_backup",
                output_dir=output_dir,
                log_level="WRN",
                force_all=False,
                sample=None,
                notebook=None,
            )

        assert result == 1
        mock_convert.assert_not_called()

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_explicit_missing_backup_dir_does_not_fallback_to_config(self, mock_convert, tmp_path):
        from remarkablesync.commands.convert_command import run_convert_command

        mock_convert.return_value = (True, {}, [])
        configured_backup = tmp_path / "configured_backup"
        configured_backup.mkdir(parents=True)
        output_dir = tmp_path / "pdf"
        output_dir.mkdir(parents=True)

        with patch(
            "remarkablesync.config.load_config", return_value={"backup_dir": str(configured_backup)}
        ):
            result = run_convert_command(
                backup_dir=tmp_path / "missing_backup",
                output_dir=output_dir,
                log_level="WRN",
                force_all=False,
                sample=None,
                notebook=None,
            )

        assert result == 1
        assert not mock_convert.called

    @patch("remarkablesync.commands.convert_command.run_conversion")
    def test_updated_only_file_parsed_as_uuids(self, mock_convert, tmp_path):
        """updated_notebooks.txt UUIDs are passed as updated_uuids set."""
        mock_convert.return_value = (True, {}, [])

        backup_dir = tmp_path / "backup"
        backup_dir.mkdir(parents=True)
        output_dir = tmp_path / "pdf"
        output_dir.mkdir(parents=True)

        updated_file = backup_dir / "updated_notebooks.txt"
        updated_file.write_text("uuid-a\nuuid-b\n", encoding="utf-8")

        from remarkablesync.commands.convert_command import run_convert_command

        run_convert_command(
            backup_dir=backup_dir,
            output_dir=output_dir,
            log_level="WRN",
            force_all=False,
            sample=None,
            notebook=None,
        )

        call_kwargs = mock_convert.call_args.kwargs
        uuids = call_kwargs.get("updated_uuids")
        assert uuids == {"uuid-a", "uuid-b"}


# ---------------------------------------------------------------------------
# sync_command
# ---------------------------------------------------------------------------


class TestRunSyncCommand:
    """Tests for sync_command.run_sync_command()."""

    def _run(self, tmp_path, **kwargs):
        from remarkablesync.commands.sync_command import run_sync_command

        backup_dir = tmp_path / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)

        defaults = {
            "backup_dir": backup_dir,
            "password": None,
            "log_level": "WRN",
            "skip_templates": False,
            "force_backup": False,
            "force_convert": False,
        }
        defaults.update(kwargs)
        return run_sync_command(**defaults)

    @patch("remarkablesync.commands.sync_command.ReMarkableBackup")
    @patch("remarkablesync.config.load_config")
    def test_successful_sync_returns_zero(self, mock_cfg, mock_backup_cls, tmp_path):
        mock_cfg.return_value = {
            "pdf_dir": str(tmp_path / "pdf"),
            "pre_sync_command": "",
            "post_sync_command": "",
        }
        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (True, set(), {})
        mock_backup.files_dir = tmp_path / "backup" / "Notebooks"
        mock_backup.templates_dir = tmp_path / "backup" / "Templates"
        mock_backup_cls.return_value = mock_backup
        (tmp_path / "pdf").mkdir(parents=True)

        result = self._run(tmp_path)
        assert result == 0

    @patch("remarkablesync.commands.sync_command.ReMarkableBackup")
    @patch("remarkablesync.config.load_config")
    def test_backup_failure_returns_one(self, mock_cfg, mock_backup_cls, tmp_path):
        mock_cfg.return_value = {
            "pdf_dir": str(tmp_path / "pdf"),
            "pre_sync_command": "",
            "post_sync_command": "",
        }
        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (False, set(), {})
        mock_backup_cls.return_value = mock_backup

        result = self._run(tmp_path)
        assert result == 1

    @patch("remarkablesync.commands.sync_command.ReMarkableBackup")
    @patch("remarkablesync.config.load_config")
    def test_keyboard_interrupt_returns_130(self, mock_cfg, mock_backup_cls, tmp_path):
        mock_cfg.return_value = {"pdf_dir": "", "pre_sync_command": "", "post_sync_command": ""}
        mock_backup = MagicMock()
        mock_backup.run_backup.side_effect = KeyboardInterrupt
        mock_backup_cls.return_value = mock_backup

        result = self._run(tmp_path)
        assert result == 130

    @patch("remarkablesync.commands.sync_command.ReMarkableBackup")
    @patch("remarkablesync.config.load_config")
    def test_exception_returns_one(self, mock_cfg, mock_backup_cls, tmp_path):
        mock_cfg.return_value = {"pdf_dir": "", "pre_sync_command": "", "post_sync_command": ""}
        mock_backup = MagicMock()
        mock_backup.run_backup.side_effect = RuntimeError("Timeout")
        mock_backup_cls.return_value = mock_backup

        result = self._run(tmp_path)
        assert result == 1

    @patch("remarkablesync.commands.sync_command.ReMarkableBackup")
    @patch("remarkablesync.config.load_config")
    def test_force_convert_passed_to_backup(self, mock_cfg, mock_backup_cls, tmp_path):
        mock_cfg.return_value = {"pdf_dir": "", "pre_sync_command": "", "post_sync_command": ""}
        mock_backup = MagicMock()
        mock_backup.run_backup.return_value = (True, set(), {})
        mock_backup.files_dir = tmp_path / "Notebooks"
        mock_backup.templates_dir = tmp_path / "Templates"
        mock_backup_cls.return_value = mock_backup

        self._run(tmp_path, force_convert=True)

        call_kwargs = mock_backup.run_backup.call_args.kwargs
        assert call_kwargs.get("force_convert_all") is True


# ---------------------------------------------------------------------------
# backup_manager
# ---------------------------------------------------------------------------


class TestBackupManager:
    """Tests for backup_manager conversion integration behavior."""

    @patch("remarkablesync.config.load_config")
    @patch("remarkablesync.rm_pdf_converter.run_conversion")
    def test_run_pdf_conversion_accepts_three_value_return(
        self, mock_run_conversion, mock_cfg, tmp_path
    ):
        from remarkablesync.backup.backup_manager import ReMarkableBackup

        mock_cfg.return_value = {"pdf_dir": str(tmp_path / "pdf"), "folders": []}
        mock_run_conversion.return_value = (True, {}, [])
        (tmp_path / "pdf").mkdir(parents=True)

        backup = ReMarkableBackup(tmp_path / "backup")
        result = backup.run_pdf_conversion({"uuid-1"}, force_convert_all=False, updated_pages={})

        assert result is True
        assert mock_run_conversion.called


# ---------------------------------------------------------------------------
# watch_command — launch args
# ---------------------------------------------------------------------------


class TestWatchLaunchArgs:
    """Tests for watch background-launch command construction."""

    def test_script_entrypoint_launches_script_directly(self, monkeypatch, tmp_path):
        """A real .py entrypoint can be launched directly."""
        from remarkablesync.commands import watch_command

        script = tmp_path / "reMarkableSync.py"
        script.write_text("print('ok')", encoding="utf-8")

        monkeypatch.setattr(sys, "argv", [str(script)])
        monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
        monkeypatch.setattr(watch_command.sys, "platform", "win32")

        args = watch_command._build_watch_launch_args()

        assert args == [str(tmp_path / "python.exe"), str(script), "watch", "--foreground"]

    def test_console_launcher_uses_module_mode(self, monkeypatch, tmp_path):
        """Installed console-script .exe launchers must be invoked via -m."""
        from remarkablesync.commands import watch_command

        launcher = tmp_path / "reMarkableSync.exe"
        launcher.write_text("", encoding="utf-8")

        monkeypatch.setattr(sys, "argv", [str(launcher)])
        monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
        monkeypatch.setattr(watch_command.sys, "platform", "win32")

        args = watch_command._build_watch_launch_args()

        assert args == [
            str(tmp_path / "python.exe"),
            "-m",
            "reMarkableSync",
            "watch",
            "--foreground",
        ]

    @pytest.mark.parametrize("platform", ["win32", "linux"])
    def test_startup_command_line_quotes_module_launch(self, platform, monkeypatch, tmp_path):
        from remarkablesync.commands import watch_command

        launcher = tmp_path / "Scripts" / "reMarkableSync.exe"
        python = tmp_path / "Python 313" / "python.exe"
        winreg = MagicMock()

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setitem(sys.modules, "winreg", winreg)
        monkeypatch.setattr(
            watch_command,
            "sys",
            SimpleNamespace(platform=platform, argv=[str(launcher)], executable=str(python)),
        )

        assert watch_command._set_startup_enabled(True)
        command = f'"{python}" -m reMarkableSync watch --foreground'
        if platform == "win32":
            assert winreg.SetValueEx.call_args.args[-1] == command
        else:
            desktop = tmp_path / ".config/autostart/remarkablesync-watch.desktop"
            assert f"Exec={command}" in desktop.read_text(encoding="utf-8").splitlines()

    @pytest.mark.parametrize("entrypoint", ["frozen", "script", "console", "homebrew", "unlinked"])
    def test_macos_startup_launch_agent(self, entrypoint, monkeypatch, tmp_path):
        from remarkablesync.commands import watch_command

        home = tmp_path / "Sync & Tools"
        python = home / "python3"
        launcher = home / "reMarkableSync"
        if entrypoint == "script":
            launcher = launcher.with_suffix(".py")
        if entrypoint in {"homebrew", "unlinked"}:
            launcher = home / "Cellar/remarkablesync/3.1.2/libexec/bin/reMarkableSync"
        stable_launcher = home / "bin/reMarkableSync"
        if entrypoint == "homebrew":
            stable_launcher.parent.mkdir(parents=True)
            stable_launcher.touch(mode=0o755)
        if entrypoint == "frozen":
            python = launcher

        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setattr(
            watch_command,
            "sys",
            SimpleNamespace(
                platform="darwin",
                argv=[str(launcher)],
                executable=str(python),
                frozen=entrypoint == "frozen",
            ),
        )

        launchers = {
            "frozen": [str(launcher)],
            "script": [str(python), str(launcher.resolve())],
            "console": [str(python), "-m", "reMarkableSync"],
            "homebrew": [str(stable_launcher.resolve())],
            "unlinked": [str(python), "-m", "reMarkableSync"],
        }
        assert watch_command._set_startup_enabled(True)
        plist = home / "Library/LaunchAgents/com.remarkablesync.watch.plist"
        assert plistlib.loads(plist.read_bytes()) == {
            "Label": "com.remarkablesync.watch",
            "ProgramArguments": [*launchers[entrypoint], "watch", "--foreground"],
            "RunAtLoad": True,
        }
        assert watch_command._set_startup_enabled(False)
        assert not plist.exists()

    @pytest.mark.parametrize("already_enabled", [False, True])
    def test_macos_startup_rejects_unserializable_args(
        self, already_enabled, monkeypatch, tmp_path, caplog
    ):
        from remarkablesync.commands import watch_command

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setattr(
            watch_command,
            "sys",
            SimpleNamespace(
                platform="darwin", frozen=True, executable=str(tmp_path / "reMarkableSync")
            ),
        )
        plist = tmp_path / "Library/LaunchAgents/com.remarkablesync.watch.plist"
        if already_enabled:
            assert watch_command._set_startup_enabled(True)
            original = plist.read_bytes()

        monkeypatch.setattr(watch_command.sys, "executable", str(tmp_path / "Sync\x01Tools"))

        assert not watch_command._set_startup_enabled(True)
        assert "Failed to serialize watch startup arguments" in caplog.text
        if already_enabled:
            assert plist.read_bytes() == original
        else:
            assert not plist.exists()


# ---------------------------------------------------------------------------
# watch_command — FileLock
# ---------------------------------------------------------------------------


class TestFileLock:
    """Tests for the watch_command FileLock."""

    def test_acquire_and_release(self, tmp_path):
        from remarkablesync.commands.watch_command import FileLock

        lock = FileLock(tmp_path / ".test.lock")
        assert lock.acquire() is True
        lock.release()
        assert not (tmp_path / ".test.lock").exists()

    def test_acquire_creates_parent_directory(self, tmp_path):
        from remarkablesync.commands.watch_command import FileLock

        lock = FileLock(tmp_path / "new" / "backup" / ".test.lock")
        assert lock.acquire() is True
        lock.release()

    def test_double_acquire_fails(self, tmp_path):
        from remarkablesync.commands.watch_command import FileLock

        lock1 = FileLock(tmp_path / ".test.lock")
        lock2 = FileLock(tmp_path / ".test.lock")
        assert lock1.acquire() is True
        try:
            result = lock2.acquire()
            assert result is False
        finally:
            lock1.release()

    def test_release_without_acquire_is_safe(self, tmp_path):
        from remarkablesync.commands.watch_command import FileLock

        lock = FileLock(tmp_path / ".test.lock")
        lock.release()  # Should not raise


# ---------------------------------------------------------------------------
# watch_command — run_watch_command (smoke test, no infinite loop)
# ---------------------------------------------------------------------------


class TestRunWatchCommand:
    """Tests for run_watch_command() — exercises setup logic with mocked loop."""

    def _make_handler_mock(self):
        """Return a mock handler that won't confuse Python's logging system."""
        import logging as _logging

        h = MagicMock(spec=_logging.Handler)
        h.level = _logging.NOTSET
        return h

    def test_quit_immediately_returns_zero(self, tmp_path, capsys):
        """Simulate quitting right away via the quit_event."""
        from remarkablesync.commands.watch_command import run_watch_command

        call_count = [0]

        def _run_once():
            call_count[0] += 1
            return 0

        tray_mock = MagicMock()
        tray_mock.quit_event.is_set.side_effect = [True]  # quit immediately
        tray_mock.paused = False
        tray_mock.interval = 300

        handler_mock = self._make_handler_mock()

        with (
            patch("remarkablesync.commands.watch_command._WatchTray", return_value=tray_mock),
            patch(
                "remarkablesync.commands.watch_command._TrayLogHandler", return_value=handler_mock
            ),
            patch("remarkablesync.commands.watch_command._interruptible_sleep"),
        ):
            result = run_watch_command(
                interval=300,
                backup_dir=tmp_path / "backup",
                run_once=_run_once,
                log_level="WRN",
                use_systray=False,
            )

        assert result == 0

    def test_run_once_called_on_each_iteration(self, tmp_path):
        """run_once should be called once per loop iteration (quit after first)."""
        from remarkablesync.commands.watch_command import run_watch_command

        call_count = [0]

        def _run_once():
            call_count[0] += 1
            return 0

        # quit_event: False (run loop body) → True (quit at top of next iteration)
        tray_mock = MagicMock()
        tray_mock.quit_event.is_set.side_effect = [False, True]
        tray_mock.paused = False
        tray_mock.interval = 300
        tray_mock.sync_now_event.is_set.return_value = False

        lock_mock = MagicMock()
        lock_mock.acquire.return_value = True

        handler_mock = self._make_handler_mock()

        with (
            patch("remarkablesync.commands.watch_command._WatchTray", return_value=tray_mock),
            patch(
                "remarkablesync.commands.watch_command._TrayLogHandler", return_value=handler_mock
            ),
            patch("remarkablesync.commands.watch_command._interruptible_sleep"),
            patch("remarkablesync.commands.watch_command.FileLock", return_value=lock_mock),
        ):
            run_watch_command(
                interval=300,
                backup_dir=tmp_path / "backup",
                run_once=_run_once,
                log_level="WRN",
                use_systray=False,
            )

        assert call_count[0] == 1

    def test_failed_run_once_increments_backoff(self, tmp_path):
        """A failing run_once should trigger exponential back-off on next cycle."""
        from remarkablesync.commands.watch_command import run_watch_command

        def _run_once():
            return 1  # failure

        # quit_event: False (run once) → True (quit next iteration)
        tray_mock = MagicMock()
        tray_mock.quit_event.is_set.side_effect = [False, True]
        tray_mock.paused = False
        tray_mock.interval = 300
        tray_mock.sync_now_event.is_set.return_value = False

        lock_mock = MagicMock()
        lock_mock.acquire.return_value = True

        handler_mock = self._make_handler_mock()

        with (
            patch("remarkablesync.commands.watch_command._WatchTray", return_value=tray_mock),
            patch(
                "remarkablesync.commands.watch_command._TrayLogHandler", return_value=handler_mock
            ),
            patch("remarkablesync.commands.watch_command._interruptible_sleep") as sleep,
            patch("remarkablesync.commands.watch_command.FileLock", return_value=lock_mock),
        ):
            run_watch_command(
                interval=300,
                backup_dir=tmp_path / "backup",
                run_once=_run_once,
                log_level="WRN",
                use_systray=False,
            )

        tray_mock.set_status.assert_any_call("Backoff", next_sync=ANY, sync_ok=False)
        sleep.assert_called_with(360, tray_mock)
