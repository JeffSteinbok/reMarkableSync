import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

GITHUB = Path(__file__).resolve().parents[1] / ".github"
MACOS_ZIP_ACTION = "./.github/actions/build-macos-zip"
ARCHIVE = "reMarkableSync-macOS.zip"


@pytest.mark.parametrize("workflow", ["build-executables.yml", "publish-release.yml"])
def test_macos_upload_uses_shared_packaging_action(workflow):
    config = yaml.safe_load((GITHUB / "workflows" / workflow).read_text(encoding="utf-8"))
    steps = config["jobs"]["build-macos"]["steps"]

    [package] = [index for index, step in enumerate(steps) if step.get("uses") == MACOS_ZIP_ACTION]
    [upload] = [
        index
        for index, step in enumerate(steps)
        if step.get("uses", "").startswith("actions/upload-artifact@")
        and ARCHIVE in step["with"]["path"].splitlines()
    ]
    assert package < upload


@pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("bash", "zip", "unzip")) or os.name == "nt",
    reason="The macOS ZIP smoke test requires Bash, zip, unzip and Unix permissions",
)
@pytest.mark.parametrize(
    ("binary_mode", "valid"),
    [(0o755, True), (0o644, False), (None, False)],
    ids=["executable", "missing-execute-bit", "directory-at-executable-path"],
)
def test_macos_zip_smoke_checks_binary_before_launcher(tmp_path, binary_mode, valid):
    package = tmp_path / "package"
    bundle = package / "reMarkableSync"
    bundle.mkdir(parents=True)
    binary = bundle / "RemarkableSync"
    if binary_mode is None:
        binary.mkdir()
    else:
        binary.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n', encoding="utf-8")
        binary.chmod(binary_mode)
    launcher = package / "reMarkableSync.sh"
    shutil.copyfile(GITHUB.parent / "release" / launcher.name, launcher)
    launcher.chmod(0o755)
    subprocess.run(["zip", "-qry", str(tmp_path / ARCHIVE), "."], cwd=package, check=True)

    action = yaml.safe_load(
        (GITHUB / "actions" / "build-macos-zip" / "action.yml").read_text(encoding="utf-8")
    )
    [smoke] = [
        step["run"]
        for step in action["runs"]["steps"]
        if step["name"] == "Smoke test extracted macOS launcher"
    ]
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", smoke],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    if valid:
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == "--help"
    else:
        assert result.returncode != 0
        assert "Expected an executable file at reMarkableSync/RemarkableSync" in result.stderr
        assert "Preparing reMarkableSync" not in result.stdout
