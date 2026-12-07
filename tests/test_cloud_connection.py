"""Tests for the read-only reMarkable Cloud connection adapter."""

import io
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from remarkablesync.backup.cloud_connection import ReMarkableCloudConnection


class FakeClient:
    def __init__(self):
        self.folder = SimpleNamespace(
            id="folder-uuid",
            hash="folder-hash",
            type="CollectionType",
            visibleName="Work",
            parent="",
            lastModified="1720000000000",
        )
        self.document = SimpleNamespace(
            id="11111111-2222-3333-4444-555555555555",
            hash="document-hash",
            type="DocumentType",
            visibleName="Meeting Notes",
            parent="folder-uuid",
            lastModified="1720000000000",
        )
        self.files = {
            self.folder.id: {
                "folder-uuid.metadata": json.dumps(
                    {
                        "type": "CollectionType",
                        "visibleName": "Work",
                        "parent": "",
                    }
                ).encode(),
                "folder-uuid.content": b'{"tags": []}',
            },
            self.document.id: {
                f"{self.document.id}.metadata": json.dumps(
                    {
                        "type": "DocumentType",
                        "visibleName": "Meeting Notes",
                        "parent": "folder-uuid",
                    }
                ).encode(),
                f"{self.document.id}.content": b'{"fileType": "notebook"}',
                f"{self.document.id}/page-1.rm": b"raw strokes",
            },
        }
        self.closed = False
        self.list_items_called = False

    def list_hydrated_items(self, refresh=False):
        assert refresh is True
        return [self.folder, self.document]

    def list_items(self, refresh=False):
        assert refresh is True
        self.list_items_called = True
        return [self.document, self.folder]

    def get_entries(self, item_hash, manifest_id=None):
        del item_hash
        entries = [
            SimpleNamespace(id=name, size=len(data))
            for name, data in self.files[manifest_id].items()
        ]
        return SimpleNamespace(entries=entries)

    def get_document(self, item_id):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in self.files[item_id].items():
                archive.writestr(name, data)
        return buffer.getvalue()

    def close(self):
        self.closed = True


def test_cloud_connection_exposes_tablet_compatible_paths(tmp_path):
    client = FakeClient()
    connection = ReMarkableCloudConnection(client=client)

    assert connection.connect() is True
    files = connection.list_files("/home/root/.local/share/remarkable/xochitl")
    paths = {file["path"] for file in files}

    assert any(path.endswith("folder-uuid.metadata") for path in paths)
    assert any(path.endswith("11111111-2222-3333-4444-555555555555.content") for path in paths)
    assert any(path.endswith("11111111-2222-3333-4444-555555555555/page-1.rm") for path in paths)

    destination = tmp_path / "page.rm"
    page_path = next(path for path in paths if path.endswith("/page-1.rm"))
    connection.get(page_path, str(destination))
    assert destination.read_bytes() == b"raw strokes"
    assert client.list_items_called is True


def test_cloud_batch_releases_each_bundle_after_its_last_selected_file(tmp_path):
    client = FakeClient()
    connection = ReMarkableCloudConnection(client=client)
    assert connection.connect()
    remote_dir = "/home/root/.local/share/remarkable/xochitl"
    first_path = f"{remote_dir}/{client.document.id}.content"
    second_path = f"{remote_dir}/{client.document.id}/page-1.rm"
    third_path = f"{remote_dir}/{client.folder.id}.content"
    destination = str(tmp_path / "contents")

    with (
        patch.object(client, "get_document", wraps=client.get_document) as get_document,
        connection.download_batch([first_path, second_path, third_path]),
    ):
        connection.get(first_path, destination)
        archive = connection._bundle
        assert archive is not None
        connection.get(second_path, destination)
        assert archive.fp is None
        assert connection._bundle is None
        get_document.assert_called_once_with(client.document.id)
        connection.get(third_path, destination)
        assert connection._bundle is None
        assert get_document.call_count == 2


def test_cloud_connection_supports_folder_metadata_scan():
    connection = ReMarkableCloudConnection(client=FakeClient())
    connection.connect()

    stdout, stderr, exit_code = connection.execute_command(
        'for f in /home/root/.local/share/remarkable/xochitl/*.metadata; do cat "$f"; done'
    )

    assert exit_code == 0
    assert stderr == ""
    assert "FILE:folder-uuid" in stdout
    assert '"visibleName": "Work"' in stdout


def test_cloud_connection_lists_folders_without_full_hydration():
    client = FakeClient()
    connection = ReMarkableCloudConnection(client=client)

    assert connection.list_top_level_folders() == ["Work"]
    assert client.list_items_called is True


def test_cloud_connection_uses_hash_when_lightweight_item_has_no_timestamp():
    item = SimpleNamespace(hash="0123456789abcdef")

    assert ReMarkableCloudConnection._mtime_for(item) == int(item.hash, 16)


def test_cloud_connection_does_not_expose_system_templates():
    connection = ReMarkableCloudConnection(client=FakeClient())
    connection.connect()

    assert connection.list_files("/usr/share/remarkable/templates") == []


def test_cloud_connection_missing_file_does_not_touch_destination(tmp_path):
    connection = ReMarkableCloudConnection(client=FakeClient())
    connection.connect()
    destination = tmp_path / "existing.metadata"
    destination.write_text("keep")

    with pytest.raises(FileNotFoundError):
        connection.get(
            "/home/root/.local/share/remarkable/xochitl/missing.metadata",
            str(destination),
        )

    assert destination.read_text() == "keep"


def test_cloud_connection_keep_policy_retains_missing_files(tmp_path):
    connection = ReMarkableCloudConnection(client=FakeClient(), missing_policy="keep")
    local_root = tmp_path / "Notebooks"
    local_file = local_root / "folder-uuid.metadata"
    local_file.parent.mkdir(parents=True)
    local_file.write_text("keep")

    connection.reconcile_missing_files(
        local_root,
        "/remote",
        [{"path": "/remote/folder-uuid.metadata"}],
    )
    archived = connection.reconcile_missing_files(local_root, "/remote", [])

    assert archived == []
    assert local_file.read_text() == "keep"


def test_cloud_connection_archive_policy_moves_previously_synced_missing_files(tmp_path):
    connection = ReMarkableCloudConnection(client=FakeClient(), missing_policy="archive")
    local_root = tmp_path / "Notebooks"
    local_file = local_root / "folder-uuid.metadata"
    local_file.parent.mkdir(parents=True)
    local_file.write_text("archive me")

    connection.reconcile_missing_files(
        local_root,
        "/remote",
        [{"path": "/remote/folder-uuid.metadata"}],
    )
    archived = connection.reconcile_missing_files(local_root, "/remote", [])

    assert not local_file.exists()
    assert len(archived) == 1
    assert archived[0].read_text() == "archive me"
    assert "Cloud Archive" in archived[0].parts


def test_cloud_connection_archive_policy_ignores_untracked_local_files(tmp_path):
    connection = ReMarkableCloudConnection(client=FakeClient(), missing_policy="archive")
    local_root = tmp_path / "Notebooks"
    local_file = local_root / "local-only.metadata"
    local_file.parent.mkdir(parents=True)
    local_file.write_text("local")

    archived = connection.reconcile_missing_files(local_root, "/remote", [])

    assert archived == []
    assert local_file.read_text() == "local"


def test_cloud_connection_rejects_unknown_missing_policy():
    with pytest.raises(ValueError, match="Unsupported cloud missing-file policy"):
        ReMarkableCloudConnection(client=FakeClient(), missing_policy="delete")
