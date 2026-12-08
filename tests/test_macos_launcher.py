import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("args", [[], ["--version"]])
def test_app_bundle_launch_uses_watch_only_without_arguments(monkeypatch, tmp_path, args):
    import reMarkableSync

    executable = tmp_path / "Applications" / "RemarkableSync.app/Contents/MacOS/RemarkableSync"
    config = tmp_path / "config.json"
    config.touch()
    cli = Mock()
    monkeypatch.setattr(reMarkableSync.sys, "platform", "darwin")
    monkeypatch.setattr(reMarkableSync.sys, "executable", str(executable))
    monkeypatch.setattr(reMarkableSync.sys, "frozen", True, raising=False)
    monkeypatch.setattr(reMarkableSync.sys, "argv", [str(executable), *args])
    monkeypatch.setattr(reMarkableSync, "cli", cli)
    monkeypatch.setattr("remarkablesync.config.get_config_path", lambda: config)

    reMarkableSync.main()

    if args:
        cli.assert_called_once_with()
    else:
        cli.assert_called_once_with(["watch", "--foreground"], obj={"macos_app": True})


@pytest.mark.skipif(os.name == "nt", reason="The macOS launcher requires Bash and Unix permissions")
def test_launcher_runs_bundled_executable_from_another_directory(tmp_path):
    package = tmp_path / "extracted package"
    bundle = package / "reMarkableSync"
    bundle.mkdir(parents=True)
    launcher = package / "reMarkableSync.sh"
    shutil.copyfile(Path(__file__).resolve().parents[1] / "release" / launcher.name, launcher)
    executable = bundle / "RemarkableSync"
    executable.write_text('#!/bin/bash\nprintf "<%s>\\n" "$@"\nexit 23\n', encoding="utf-8")
    executable.chmod(0o644)

    result = subprocess.run(
        ["bash", str(launcher), "--option", "value with spaces"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 23
    assert result.stdout.splitlines()[-2:] == ["<--option>", "<value with spaces>"]
