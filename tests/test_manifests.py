"""Tests for backup directory manifest paths."""

import pytest

from remarkablesync.utils import BackupManifest, write_manifest


def test_manifest_writer_rejects_arbitrary_file_paths(tmp_path):
    outside = tmp_path / "updated_notebooks.txt"

    # The old pipeline picked the destination file outside the backup directory.
    with pytest.raises(TypeError, match="BackupManifest"):
        write_manifest(outside, ["notebook-id"], "updated_notebooks")

    assert not outside.exists()


@pytest.mark.parametrize("manifest", list(BackupManifest))
def test_manifests_are_isolated_by_backup_directory(tmp_path, manifest):
    first = tmp_path / "first"
    second = tmp_path / "second"
    previous = tmp_path / manifest.value
    previous.write_text("old manifest", encoding="utf-8")

    write_manifest(first, manifest, ["first entry"])
    write_manifest(second, manifest, ["second entry"])
    write_manifest(first, manifest, [])

    assert (first / manifest.value).read_text(encoding="utf-8") == ""
    assert (second / manifest.value).read_text(encoding="utf-8") == "second entry"
    assert previous.read_text(encoding="utf-8") == "old manifest"
