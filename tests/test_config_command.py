import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# _parse_folder_metadata tests
# ---------------------------------------------------------------------------


class TestParseFolderMetadata:
    """Tests for _parse_folder_metadata utility."""

    def test_parses_toplevel_collection(self):
        """Extracts folder name from top-level collection."""
        from src.commands.config_command import _parse_folder_metadata

        folders = []
        metadata = json.dumps({"type": "CollectionType", "parent": "", "visibleName": "Work"})

        _parse_folder_metadata(metadata, folders)

        assert folders == ["Work"]

    def test_ignores_nested_collection(self):
        """Ignores collections that have a parent."""
        from src.commands.config_command import _parse_folder_metadata

        folders = []
        metadata = json.dumps(
            {"type": "CollectionType", "parent": "some-uuid", "visibleName": "Subfolder"}
        )

        _parse_folder_metadata(metadata, folders)

        assert folders == []

    def test_ignores_document_type(self):
        """Ignores DocumentType metadata."""
        from src.commands.config_command import _parse_folder_metadata

        folders = []
        metadata = json.dumps({"type": "DocumentType", "parent": "", "visibleName": "My Notebook"})

        _parse_folder_metadata(metadata, folders)

        assert folders == []

    def test_handles_empty_string(self):
        """Handles empty JSON string gracefully."""
        from src.commands.config_command import _parse_folder_metadata

        folders = []
        _parse_folder_metadata("", folders)
        assert folders == []

    def test_handles_whitespace_only(self):
        """Handles whitespace-only input."""
        from src.commands.config_command import _parse_folder_metadata

        folders = []
        _parse_folder_metadata("   \n\t  ", folders)
        assert folders == []

    def test_handles_invalid_json(self):
        """Handles malformed JSON gracefully."""
        from src.commands.config_command import _parse_folder_metadata

        folders = []
        _parse_folder_metadata("not valid json {", folders)
        assert folders == []

    def test_handles_missing_visible_name(self):
        """Ignores folders without visibleName."""
        from src.commands.config_command import _parse_folder_metadata

        folders = []
        metadata = json.dumps({"type": "CollectionType", "parent": ""})

        _parse_folder_metadata(metadata, folders)

        assert folders == []

    def test_multiple_calls_accumulate(self):
        """Multiple calls accumulate folder names."""
        from src.commands.config_command import _parse_folder_metadata

        folders = []

        _parse_folder_metadata(
            json.dumps({"type": "CollectionType", "parent": "", "visibleName": "Work"}), folders
        )

        _parse_folder_metadata(
            json.dumps({"type": "CollectionType", "parent": "", "visibleName": "Personal"}), folders
        )

        assert folders == ["Work", "Personal"]


# ---------------------------------------------------------------------------
# _print_status_message tests
# ---------------------------------------------------------------------------


class TestPrintStatusMessage:
    """Tests for _print_status_message utility."""

    def test_success_message_runs(self, capsys):
        """Success messages use green styling."""
        from src.commands.config_command import _print_status_message

        _print_status_message("Configuration saved!", success=True)
        # Just verify it doesn't crash - Rich output is hard to test

    def test_failure_message_runs(self, capsys):
        """Failure/abort messages use yellow styling."""
        from src.commands.config_command import _print_status_message

        _print_status_message("Aborted.", success=False)
        # Just verify it doesn't crash


# ---------------------------------------------------------------------------
# print_config_summary tests
# ---------------------------------------------------------------------------


class TestPrintConfigSummary:
    """Tests for print_config_summary utility."""

    def test_prints_usb_mode(self, capsys):
        """Prints USB connection mode."""
        from src.commands.config_command import print_config_summary

        cfg = {
            "connection_mode": "usb",
            "backup_dir": "/tmp/backup",
        }

        print_config_summary(cfg)

    def test_prints_wifi_mode_with_host(self, capsys):
        """Prints WiFi mode with host."""
        from src.commands.config_command import print_config_summary

        cfg = {
            "connection_mode": "wifi",
            "wifi_host": "192.168.1.100",
            "backup_dir": "/tmp/backup",
        }

        print_config_summary(cfg)

    def test_prints_cloud_auth_storage(self, capsys):
        """Cloud mode identifies keyring-backed authentication."""
        from src.commands.config_command import print_config_summary

        print_config_summary(
            {
                "connection_mode": "cloud",
                "backup_dir": "/tmp/backup",
            }
        )

        assert "device token in system keyring" in capsys.readouterr().out

    def test_prints_password_masked(self, capsys):
        """Password is shown as masked."""
        from src.commands.config_command import print_config_summary

        cfg = {
            "connection_mode": "usb",
            "password": "secret123",
            "backup_dir": "/tmp/backup",
        }

        print_config_summary(cfg)

    def test_handles_missing_optional_fields(self, capsys):
        """Handles missing optional config fields."""
        from src.commands.config_command import print_config_summary

        cfg = {}

        print_config_summary(cfg)

    def test_prints_with_config_path(self, capsys):
        """Prints config file path when provided."""
        from src.commands.config_command import print_config_summary

        cfg = {
            "connection_mode": "usb",
        }

        print_config_summary(cfg, config_path="/path/to/config.json")

    def test_prints_sync_actions(self, capsys):
        """Prints sync actions when present."""
        from src.commands.config_command import print_config_summary

        cfg = {
            "connection_mode": "usb",
            "sync_actions": ["backup", "convert"],
        }

        print_config_summary(cfg)

    def test_prints_ai_provider(self, capsys):
        """Prints AI provider when OCR is enabled."""
        from src.commands.config_command import print_config_summary

        cfg = {
            "connection_mode": "usb",
            "sync_actions": ["ocr"],
            "ai_provider": "github",
            "ai_model": "gpt-4o",
        }

        print_config_summary(cfg)

    def test_prints_folders(self, capsys):
        """Prints selected folders."""
        from src.commands.config_command import print_config_summary

        cfg = {
            "connection_mode": "usb",
            "folders": ["Work", "Personal", "Archive"],
        }

        print_config_summary(cfg)


# ---------------------------------------------------------------------------
# Existing tests
# ---------------------------------------------------------------------------


class _Prompt:
    def __init__(self, value):
        self._value = value

    def execute(self):
        return self._value


class FakeInquirer:
    def __init__(self, responses):
        self._responses = list(responses)

    def _next(self):
        if not self._responses:
            raise AssertionError("No prompt response left in test.")
        return _Prompt(self._responses.pop(0))

    def select(self, **_kwargs):
        return self._next()

    def text(self, **_kwargs):
        return self._next()

    def confirm(self, **_kwargs):
        return self._next()

    def secret(self, **_kwargs):
        return self._next()

    def checkbox(self, **_kwargs):
        return self._next()


class TestConfigureCloudAuth:
    """Tests for the cloud pairing step in the config wizard."""

    @patch("src.backup.cloud_connection.ReMarkableCloudConnection")
    def test_pairs_new_cloud_device(self, mock_connection_cls, capsys):
        from src.commands.config_command import _configure_cloud_auth

        connection = MagicMock()
        connection.get_saved_password.return_value = None
        connection.authenticate.return_value = True
        mock_connection_cls.return_value = connection

        result = _configure_cloud_auth(FakeInquirer(["abcdefgh"]))

        assert result is True
        connection.authenticate.assert_called_once_with(pairing_code="abcdefgh")
        connection.disconnect.assert_called_once()
        assert "token saved to keyring" in capsys.readouterr().out

    @patch("src.backup.cloud_connection.ReMarkableCloudConnection")
    def test_verifies_existing_cloud_token(self, mock_connection_cls, capsys):
        from src.commands.config_command import _configure_cloud_auth

        connection = MagicMock()
        connection.get_saved_password.return_value = "saved-token"
        connection.authenticate.return_value = True
        mock_connection_cls.return_value = connection

        result = _configure_cloud_auth(FakeInquirer([]))

        assert result is True
        connection.authenticate.assert_called_once_with()
        connection.disconnect.assert_called_once()
        assert "authentication verified" in capsys.readouterr().out

    @patch("src.backup.cloud_connection.ReMarkableCloudConnection")
    def test_rejects_invalid_pairing_code(self, mock_connection_cls, capsys):
        from src.commands.config_command import _configure_cloud_auth

        connection = MagicMock()
        connection.get_saved_password.return_value = None
        mock_connection_cls.return_value = connection

        result = _configure_cloud_auth(FakeInquirer(["short"]))

        assert result is False
        connection.authenticate.assert_not_called()
        connection.disconnect.assert_called_once()
        assert "must be 8 characters" in capsys.readouterr().out

    @patch("src.backup.cloud_connection.ReMarkableCloudConnection")
    def test_reports_cloud_authentication_failure(self, mock_connection_cls, capsys):
        from src.commands.config_command import _configure_cloud_auth

        connection = MagicMock()
        connection.get_saved_password.return_value = "expired-token"
        connection.authenticate.side_effect = RuntimeError("token expired")
        mock_connection_cls.return_value = connection

        result = _configure_cloud_auth(FakeInquirer([]))

        assert result is False
        connection.disconnect.assert_called_once()
        assert "token expired" in capsys.readouterr().out


def test_run_config_command_without_ocr_preserves_embed_images(capsys):
    from src.backup import InMemoryCredentialStore
    from src.commands.config_command import run_config_command

    credentials = MagicMock(wraps=InMemoryCredentialStore())
    credentials.set_password("reMarkableSync", "reMarkable_ssh", "saved-password")
    credentials.reset_mock()
    fake_inquirer = FakeInquirer(
        [
            "usb",  # connection mode
            False,  # change saved SSH password?
            "/tmp/backup",  # backup dir
            "pdf",  # sync action
            "/tmp/pdf",  # pdf dir
            "",  # pre_sync_command
            "",  # post_sync_command
            False,  # connect to tablet to select folders?
        ]
    )
    fake_inquirer_module = types.ModuleType("InquirerPy")
    fake_inquirer_module.inquirer = fake_inquirer
    fake_separator_module = types.ModuleType("InquirerPy.separator")
    fake_separator_module.Separator = object

    with patch.dict(
        sys.modules,
        {"InquirerPy": fake_inquirer_module, "InquirerPy.separator": fake_separator_module},
    ):
        with (
            patch(
                "src.commands.config_command.load_config",
                return_value={
                    "connection_mode": "usb",
                    "wifi_host": "",
                    "password_in_keyring": True,
                    "backup_dir": "/tmp/old-backup",
                    "pdf_dir": "/tmp/old-pdf",
                    "folders": [],
                    "sync_actions": ["backup", "pdf"],
                    "ocr_enabled": False,
                    "output_dir": "",
                    "embed_images": False,
                    "ai_provider": "github",
                    "ai_model": "",
                    "pre_sync_command": "",
                    "post_sync_command": "",
                },
            ),
            patch("src.commands.config_command._get_folder_choices_live", return_value=[]),
            patch("src.backup.credential_store.create_credential_store", return_value=credentials),
            patch(
                "src.commands.config_command.save_config", return_value=Path("/tmp/config.json")
            ) as mock_save,
        ):
            assert run_config_command() == 0

    assert mock_save.call_count == 1
    saved = mock_save.call_args.args[0]
    assert not saved["embed_images"]
    assert saved["password_in_keyring"]
    assert "password" not in saved
    assert "SSH password: (saved)" in capsys.readouterr().out
    credentials.set_password.assert_not_called()
    assert credentials.get_password("reMarkableSync", "reMarkable_ssh") == "saved-password"


@pytest.mark.parametrize(
    ("existing_password", "keyring_flag", "consent", "expected_password"),
    [
        (True, False, None, True),
        (False, True, False, False),
        (False, False, True, True),
    ],
    ids=["saved-without-flag", "stale-flag-decline", "new-password-consent"],
)
def test_wifi_setup_reuses_wizard_password(
    existing_password, keyring_flag, consent, expected_password, capsys
):
    from src.backup import InMemoryCredentialStore
    from src.commands.config_command import _run_wizard

    password = "test-credential"
    credentials = MagicMock(wraps=InMemoryCredentialStore())
    if existing_password:
        credentials.set_password("reMarkableSync", "reMarkable_ssh", password)
        credentials.reset_mock()
    password_responses = [False] if existing_password else [password, consent]
    fake_inquirer = FakeInquirer(
        [
            "wifi",
            *password_responses,
            False,  # WiFi SSH is not enabled
            True,  # Enable WiFi SSH via USB
            "192.0.2.1",
            "/tmp/backup",
            "backup",
            "",
            "",
            True,  # Discover folders over WiFi
        ]
    )
    fake_inquirer.secret = MagicMock(wraps=fake_inquirer.secret)
    fake_inquirer.confirm = MagicMock(wraps=fake_inquirer.confirm)

    with (
        patch("src.backup.credential_store.create_credential_store", return_value=credentials),
        patch("src.commands.config_command._enable_wifi_ssh", return_value="192.0.2.1") as enable,
        patch(
            "src.commands.config_command._get_folder_choices_live", return_value=[]
        ) as get_folders,
        patch(
            "src.commands.config_command.save_config", return_value=Path("/tmp/config.json")
        ) as save,
    ):
        assert _run_wizard({"password_in_keyring": keyring_flag}, fake_inquirer) == 0

    assert fake_inquirer.secret.call_count == (0 if existing_password else 1)
    save_prompts = [
        prompt
        for prompt in fake_inquirer.confirm.call_args_list
        if prompt.kwargs["message"] == "Save password to system keyring?"
    ]
    assert len(save_prompts) == (0 if existing_password else 1)
    credentials.get_password.assert_called_once_with("reMarkableSync", "reMarkable_ssh")
    enable.assert_called_once_with(password)
    get_folders.assert_called_once_with(
        "wifi", password, "192.0.2.1", pre_sync_command="", post_sync_command=""
    )
    if consent:
        credentials.set_password.assert_called_once_with(
            "reMarkableSync", "reMarkable_ssh", password
        )
    else:
        credentials.set_password.assert_not_called()
    saved = save.call_args.args[0]
    assert saved["password_in_keyring"] is expected_password
    assert "password" not in saved
    output = capsys.readouterr().out
    assert ("SSH password: (saved)" if existing_password else "SSH password: (not set)") in output
    assert password not in output


def test_run_config_command_saves_cloud_missing_policy(capsys):
    from src.commands.config_command import _run_wizard

    fake_inquirer = FakeInquirer(
        [
            "cloud",
            "archive",
            "/tmp/cloud-backup",
            "backup",
            "",
            "",
            False,
        ]
    )
    current = {
        "connection_mode": "usb",
        "cloud_missing_policy": "keep",
        "backup_dir": "",
        "folders": [],
        "sync_actions": ["backup"],
        "ocr_enabled": False,
        "output_dir": "",
        "embed_images": True,
        "ai_provider": "github",
        "ai_model": "",
        "pre_sync_command": "",
        "post_sync_command": "",
    }

    with (
        patch("src.commands.config_command._configure_cloud_auth", return_value=True),
        patch(
            "src.commands.config_command.save_config",
            return_value=Path("/tmp/config.json"),
        ) as mock_save,
    ):
        assert _run_wizard(current, fake_inquirer) == 0

    saved = mock_save.call_args.args[0]
    assert saved["connection_mode"] == "cloud"
    assert saved["cloud_missing_policy"] == "archive"
    output = capsys.readouterr().out
    assert "No Connect" in output
    assert "connections.html" in output
    assert "reMarkableSync watch" in output
    assert "reMarkableSync --help" in output


def test_main_without_config_requires_running_config_first(capsys, tmp_path):
    import reMarkableSync

    missing = tmp_path / "remarkablesync" / "config.json"

    with (
        patch("src.config.get_config_path", return_value=missing),
        patch.object(sys, "argv", ["reMarkableSync.py"]),
        patch.object(reMarkableSync, "cli") as mock_cli,
        pytest.raises(SystemExit) as raised,
    ):
        reMarkableSync.main()

    assert raised.value.code == 1
    err = capsys.readouterr().err
    assert "No configuration found." in err
    assert "Run: reMarkableSync config" in err
    mock_cli.assert_not_called()


@pytest.mark.parametrize("folders", [[], ["Work", "Personal"]])
def test_cloud_folder_choices_include_root_only_when_folders_exist(folders):
    from src.commands.config_command import _get_cloud_folder_choices

    with patch("src.backup.cloud_connection.ReMarkableCloudConnection") as connection:
        cloud = connection.return_value
        cloud.list_top_level_folders.return_value = folders

        choices = _get_cloud_folder_choices()

    assert [choice["value"] for choice in choices] == (["(Root)", *folders] if folders else [])
    cloud.disconnect.assert_called_once()
