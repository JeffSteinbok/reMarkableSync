"""
Tests for the config module and mock connection.

Verifies config save/load round-trips and that the mock connection
correctly serves fixture data.
"""

import json
from unittest.mock import patch

import pytest

from tests.mock_connection import MockConnection


@pytest.mark.parametrize("system", ["Windows", "Darwin", "Linux"])
def test_runtime_storage_uses_local_platform_directories(monkeypatch, tmp_path, system):
    from pathlib import Path

    from remarkablesync.config import get_log_dir, get_runtime_dir

    monkeypatch.setattr("remarkablesync.config.platform.system", lambda: system)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    bases = {
        "Windows": tmp_path / "local",
        "Darwin": tmp_path / "home" / "Library" / "Caches",
        "Linux": tmp_path / "state",
    }

    assert get_runtime_dir() == bases[system] / "remarkablesync"
    assert get_log_dir() == get_runtime_dir() / "logs"


def test_macos_app_logs_use_application_support(monkeypatch, tmp_path):
    from remarkablesync.config import get_log_dir

    monkeypatch.setattr("remarkablesync.config.is_macos_app", lambda: True)
    monkeypatch.setattr("remarkablesync.config.get_config_dir", lambda: tmp_path / "data")

    assert get_log_dir() == tmp_path / "data" / "logs"


def test_local_locks_preserve_per_backup_identity(monkeypatch, tmp_path):
    from remarkablesync.config import get_lock_dir

    runtime = tmp_path / "local"
    monkeypatch.setattr("remarkablesync.config.get_runtime_dir", lambda: runtime)
    backup = tmp_path / "OneDrive" / "backup"

    first = get_lock_dir(backup)

    assert first.is_relative_to(runtime)
    assert first == get_lock_dir(backup.parent / "other" / ".." / "backup")
    assert first != get_lock_dir(backup.parent / "different-backup")


def test_macos_app_backup_default_is_independent_of_working_directory(monkeypatch, tmp_path):
    from remarkablesync.config import resolve_backup_dir

    monkeypatch.setattr("remarkablesync.config.is_macos_app", lambda: True)
    monkeypatch.setattr("remarkablesync.config.get_config_dir", lambda: tmp_path / "data")

    assert resolve_backup_dir(None, {}) == tmp_path / "data" / "backup"
    assert resolve_backup_dir(None, {"backup_dir": str(tmp_path / "custom")}) == tmp_path / "custom"


@pytest.mark.parametrize("stored_password", [None, "current-password"])
def test_load_config_migrates_legacy_password_without_replacing_keyring(
    monkeypatch, tmp_path, stored_password
):
    from remarkablesync.backup.credential_store import InMemoryCredentialStore
    from remarkablesync.config import load_config

    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"password": "legacy-password", "password_in_keyring": False}),
        encoding="utf-8",
    )
    credentials = InMemoryCredentialStore()
    service, username = "reMarkableSync", "reMarkable_ssh"
    if stored_password is not None:
        credentials.set_password(service, username, stored_password)
    monkeypatch.setattr("remarkablesync.config.get_config_path", lambda: path)
    monkeypatch.setattr(
        "remarkablesync.backup.credential_store.create_credential_store", lambda **_: credentials
    )

    loaded = load_config()

    assert credentials.get_password(service, username) == (stored_password or "legacy-password")
    assert loaded["password_in_keyring"] is True
    assert "password" not in loaded
    assert "password" not in json.loads(path.read_text(encoding="utf-8"))


class TestMockConnection:
    """Tests for the mock tablet connection."""

    def test_connect_disconnect(self):
        mock = MockConnection()
        assert mock.connect() is True
        mock.disconnect()

    def test_list_files(self):
        mock = MockConnection()
        mock.connect()
        files = mock.list_files("/home/root/.local/share/remarkable/xochitl")
        assert len(files) > 0
        for f in files:
            assert "path" in f
            assert "mtime" in f
            assert "size" in f
            assert f["path"].startswith("/home/root/.local/share/remarkable/xochitl/")

    def test_execute_find_stat(self):
        mock = MockConnection()
        mock.connect()
        stdout, stderr, exit_code = mock.execute_command(
            "find /home/root/.local/share/remarkable/xochitl -type f -exec stat -c '%Y %s %n' {} \\;"
        )
        assert exit_code == 0
        assert stderr == ""
        lines = [line for line in stdout.strip().split("\n") if line]
        assert len(lines) > 0
        # Each line should be: mtime size path
        for line in lines:
            parts = line.split(" ", 2)
            assert len(parts) == 3
            assert parts[0].isdigit()
            assert parts[1].isdigit()

    def test_execute_cat(self):
        mock = MockConnection()
        mock.connect()
        stdout, stderr, exit_code = mock.execute_command(
            "cat /home/root/.local/share/remarkable/xochitl/aaaa1111-2222-3333-4444-555566667777.metadata"
        )
        assert exit_code == 0
        data = json.loads(stdout)
        assert data["visibleName"] == "Work"
        assert data["type"] == "CollectionType"

    def test_get_top_level_folders(self):
        mock = MockConnection()
        mock.connect()
        folders = mock.get_top_level_folders()
        names = [f["name"] for f in folders]
        assert "Work" in names
        assert "Personal" in names
        assert "Quick sheets" in names
        # "Meeting Notes" is inside Work, should NOT appear
        assert "Meeting Notes" not in names

    def test_get_file_copy(self, tmp_path):
        mock = MockConnection()
        mock.connect()
        dest = tmp_path / "test.metadata"
        mock.get(
            "/home/root/.local/share/remarkable/xochitl/aaaa1111-2222-3333-4444-555566667777.metadata",
            str(dest),
        )
        assert dest.exists()
        data = json.loads(dest.read_text())
        assert data["visibleName"] == "Work"

    def test_not_connected_raises(self):
        mock = MockConnection()
        with pytest.raises(ConnectionError):
            mock.execute_command("ls")
        with pytest.raises(ConnectionError):
            mock.list_files("/home/root/.local/share/remarkable/xochitl")


class TestConfigModule:
    """Tests for the config save/load logic."""

    def test_load_defaults_when_no_file(self, tmp_path):
        from remarkablesync.config import DEFAULT_CONFIG, load_config

        fake_path = tmp_path / "nonexistent" / "config.json"
        with patch("remarkablesync.config.get_config_path", return_value=fake_path):
            config = load_config()
        assert config == DEFAULT_CONFIG

    def test_save_and_load_round_trip(self, tmp_path):
        """Test that config can be saved and loaded correctly.

        Note: password field is intentionally stripped on save for security.
        Use password_in_keyring flag instead.
        """
        from remarkablesync.config import load_config, save_config

        fake_path = tmp_path / "remarkablesync" / "config.json"
        test_config = {
            "connection_mode": "wifi",
            "wifi_host": "192.168.1.50",
            "password_in_keyring": True,  # Flag only, actual password in keyring
            "folders": ["Work", "Personal"],
            "sync_actions": ["backup", "pdf", "ocr"],
            "ocr_output_dir": "",
            "output_dir": "~/Documents/Markdown/Notes",
            "pdf_dir": "~/Documents/RemarkableSync/PDF",
            "ai_provider": "github",
            "embed_images": True,
            "ai_model": "",
            "ocr_custom_instructions": "",
            "pre_sync_command": "",
            "post_sync_command": "",
        }

        with patch("remarkablesync.config.get_config_path", return_value=fake_path):
            save_config(test_config)
            loaded = load_config()

        # config_version is added on save
        assert loaded["connection_mode"] == test_config["connection_mode"]
        assert loaded["wifi_host"] == test_config["wifi_host"]
        assert loaded["password_in_keyring"] == test_config["password_in_keyring"]
        assert loaded["folders"] == test_config["folders"]
        assert "password" not in loaded  # Never stored in config

    def test_legacy_ocr_enabled_is_ignored_on_load_and_save(self, tmp_path):
        from remarkablesync.config import load_config, save_config

        path = tmp_path / "config.json"
        legacy = {"ocr_enabled": False, "sync_actions": ["ocr"]}
        path.write_text(json.dumps(legacy), encoding="utf-8")

        with patch("remarkablesync.config.get_config_path", return_value=path):
            loaded = load_config()
            assert "ocr_enabled" not in loaded
            assert loaded["sync_actions"] == ["backup", "pdf", "ocr"]

            save_config(legacy)
            assert "ocr_enabled" not in json.loads(path.read_text(encoding="utf-8"))

    def test_load_merges_new_keys(self, tmp_path):
        """Config saved with older version (missing keys) gets defaults merged."""
        from remarkablesync.config import load_config

        fake_path = tmp_path / "config.json"
        fake_path.parent.mkdir(parents=True, exist_ok=True)
        # Write a minimal config missing some keys
        fake_path.write_text(json.dumps({"connection_mode": "wifi"}))

        with patch("remarkablesync.config.get_config_path", return_value=fake_path):
            loaded = load_config()

        assert loaded["connection_mode"] == "wifi"
        assert loaded["cloud_missing_policy"] == "keep"
        assert "sync_actions" in loaded  # merged from defaults
        assert loaded["sync_actions"] == ["backup", "pdf", "ocr"]  # default + cascade
