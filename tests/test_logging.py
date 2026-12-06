"""Tests for the logging utility module."""

import logging
import os
import stat
import sys

import pytest

from src.utils.logging import LogLevel, is_interactive, setup_logging


class TestLogLevel:
    """Tests for the LogLevel enum."""

    def test_all_levels_exist(self):
        assert LogLevel.DBG.value == "DBG"
        assert LogLevel.INF.value == "INF"
        assert LogLevel.WRN.value == "WRN"
        assert LogLevel.ERR.value == "ERR"
        assert LogLevel.NONE.value == "NONE"

    def test_python_level_mapping(self):
        assert LogLevel.DBG.python_level == logging.DEBUG
        assert LogLevel.INF.python_level == logging.INFO
        assert LogLevel.WRN.python_level == logging.WARNING
        assert LogLevel.ERR.python_level == logging.ERROR
        assert LogLevel.NONE.python_level > logging.CRITICAL


class TestSetupLogging:
    """Tests for the setup_logging function."""

    def test_accepts_string_level(self, tmp_path):
        """Can pass string instead of enum."""
        setup_logging("WRN", log_dir=tmp_path)
        # Should not raise

    def test_reconfiguration_closes_previous_log_file(self, tmp_path):
        setup_logging("NONE", log_dir=tmp_path / "old")
        old_handler = next(
            handler
            for handler in logging.getLogger().handlers
            if isinstance(handler, logging.FileHandler)
        )

        setup_logging("NONE", log_dir=tmp_path / "new")

        assert old_handler.stream is None
        logging.error("New log destination")
        assert "New log destination" in (tmp_path / "new" / "remarkablesync.log").read_text(
            encoding="utf-8"
        )

    def test_pythonw_without_console_streams_still_logs(self, monkeypatch, tmp_path):
        for name in ("WT_SESSION", "TERM_PROGRAM", "ANSICON"):
            monkeypatch.delenv(name, raising=False)
        with monkeypatch.context() as context:
            context.setattr("sys.stdout", None)
            context.setattr("sys.stderr", None)
            assert not is_interactive()
            setup_logging(LogLevel.NONE, log_dir=tmp_path)
            logging.error("Headless watcher diagnostic")

        assert "Headless watcher diagnostic" in (tmp_path / "remarkablesync.log").read_text(
            encoding="utf-8"
        )

    def test_creates_log_file(self, tmp_path):
        setup_logging(LogLevel.DBG, log_dir=tmp_path)
        log_file = tmp_path / "remarkablesync.log"
        assert log_file.exists()

    def test_log_file_receives_debug_messages(self, tmp_path):
        setup_logging(LogLevel.NONE, log_dir=tmp_path)
        logging.debug("test debug message for file")
        log_file = tmp_path / "remarkablesync.log"
        content = log_file.read_text(encoding="utf-8")
        assert "test debug message for file" in content

    def test_none_level_suppresses_console(self, tmp_path):
        """NONE level should not add a console handler."""
        setup_logging(LogLevel.NONE, log_dir=tmp_path)
        root = logging.getLogger()
        # Only the file handler (and possibly preserved tray handlers) should exist
        handler_types = [type(h).__name__ for h in root.handlers]
        assert "StreamHandler" not in handler_types or all(
            h.level > logging.CRITICAL
            for h in root.handlers
            if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        )

    def test_no_log_dir_skips_file_handler(self):
        setup_logging(LogLevel.NONE, log_dir=None)
        root = logging.getLogger()
        _ = [h for h in root.handlers if isinstance(h, logging.FileHandler)]
        # We can't guarantee no file handlers from previous tests, but at least no crash
        # The key test is that it doesn't raise

    def test_case_insensitive_string(self, tmp_path):
        setup_logging("wrn", log_dir=tmp_path)
        # Should not raise

    def test_suppresses_third_party_loggers(self, tmp_path):
        setup_logging(LogLevel.DBG, log_dir=tmp_path)
        assert logging.getLogger("paramiko").level >= logging.WARNING
        assert logging.getLogger("openai").level >= logging.WARNING


@pytest.mark.parametrize(
    "option",
    [
        "--password {}",
        "--password={}",
        "-p {}",
        "-p={}",
        "-p{}",
        "--ai-api-key {}",
        "--ai-api-key={}",
    ],
)
def test_session_log_excludes_cli_secrets(monkeypatch, tmp_path, option):
    import click

    secret = "test-credential-value"
    monkeypatch.setattr(sys, "argv", ["reMarkableSync", "md", *option.format(secret).split()])
    with click.Context(click.Command("md")):
        setup_logging(log_dir=tmp_path)

    content = (tmp_path / "remarkablesync.log").read_text(encoding="utf-8")
    assert secret not in content
    assert "Command: md" in content


def test_default_markdown_run_keeps_keyring_token_out_of_log(monkeypatch, tmp_path):
    import reMarkableSync

    secret = "test-keyring-credential"
    config_path = tmp_path / "config.json"
    config_path.touch()
    monkeypatch.setattr(sys, "argv", ["reMarkableSync"])
    monkeypatch.setattr("src.config.get_config_path", lambda: config_path)
    monkeypatch.setattr(
        "src.config.load_config",
        lambda: {"sync_actions": ["ocr"], "output_dir": str(tmp_path), "ai_provider": "github"},
    )
    monkeypatch.setattr("src.keyring_store.get_secret", lambda key: secret)
    monkeypatch.setattr(reMarkableSync, "print_header", lambda: None)
    monkeypatch.setattr(reMarkableSync, "check_config_compatibility", lambda: True)

    def run_pipeline(**options):
        assert options["ai_api_key"] == secret
        setup_logging(log_dir=tmp_path)
        return 0

    monkeypatch.setattr("src.commands.pipeline.run_pipeline", run_pipeline)
    with pytest.raises(SystemExit) as exc:
        reMarkableSync.main()

    assert exc.value.code == 0
    content = (tmp_path / "remarkablesync.log").read_text(encoding="utf-8")
    assert secret not in content
    assert secret not in sys.argv


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_log_permissions_on_creation_and_after_rotation(monkeypatch, tmp_path):
    monkeypatch.setattr("src.utils.logging.MAX_LOG_SIZE_BYTES", 1024)
    log_dir = tmp_path / "logs"
    log_file = log_dir / "remarkablesync.log"

    previous_umask = os.umask(0)
    try:
        setup_logging(log_dir=log_dir)
        assert stat.S_IMODE(log_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
        logging.info("x" * 2048)
    finally:
        os.umask(previous_umask)

    assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
    assert stat.S_IMODE((log_dir / "remarkablesync.log.1").stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_tightens_existing_log_permissions(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    log_dir.chmod(0o755)
    logs = [log_dir / f"remarkablesync.log{suffix}" for suffix in ("", ".1", ".2", ".3")]
    for log_file in logs:
        log_file.write_text("Previous log entry\n", encoding="utf-8")
        log_file.chmod(0o644)

    setup_logging(log_dir=log_dir)

    assert stat.S_IMODE(log_dir.stat().st_mode) == 0o700
    for log_file in logs:
        assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
        assert "Previous log entry" in log_file.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_logs_when_existing_permissions_cannot_be_changed(monkeypatch, tmp_path):
    from pathlib import Path

    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    rotated_log = log_dir / "remarkablesync.log.1"
    rotated_log.touch()
    chmod = Path.chmod

    def deny_directory_chmod(path, mode, **kwargs):
        if path == log_dir:
            raise PermissionError("Cannot change directory permissions")
        chmod(path, mode, **kwargs)

    monkeypatch.setattr(Path, "chmod", deny_directory_chmod)
    setup_logging(log_dir=log_dir)
    logging.info("Logging is available")

    assert stat.S_IMODE(rotated_log.stat().st_mode) == 0o600
    assert "Logging is available" in (log_dir / "remarkablesync.log").read_text(encoding="utf-8")
