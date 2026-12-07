import os
import shutil
import subprocess
from pathlib import Path

import pytest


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
