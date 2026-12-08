import os
import subprocess
import sys
import tarfile
from configparser import ConfigParser
from pathlib import Path
from zipfile import ZipFile


def test_distribution_layout(tmp_path):
    root = Path(__file__).resolve().parents[1]
    dist = tmp_path / "dist"
    subprocess.run(
        [sys.executable, "-m", "build", "--outdir", str(dist)],
        cwd=root,
        env={**os.environ, "PIP_CONSTRAINT": str(root / "requirements-constraints.txt")},
        check=True,
    )

    with tarfile.open(next(dist.glob("*.tar.gz"))) as sdist:
        paths = {name.partition("/")[2] for name in sdist.getnames()}
        assert {
            "requirements.txt",
            "requirements-build.txt",
            "requirements-constraints.txt",
        } <= paths
        assert not any(path == "tests" or path.startswith("tests/") for path in paths)
        assert "requirements-dev.txt" not in paths

    with ZipFile(next(dist.glob("*.whl"))) as wheel:
        paths = set(wheel.namelist())
        assert not any(path == "src.py" or path.startswith("src/") for path in paths)
        assert {"reMarkableSync.py", "remarkablesync/__init__.py"} <= paths
        assert {
            "remarkablesync/_vendor/rmc/LICENSE",
            "remarkablesync/_vendor/rmc/README.md",
            "remarkablesync/_vendor/rmc/exporters/svg.py",
            "remarkablesync/_vendor/rmscene/LICENSE",
            "remarkablesync/_vendor/rmscene/README.md",
            "remarkablesync/_vendor/rmscene/scene_stream.py",
        } <= paths
        assert wheel.read("remarkablesync/logo.png") == (root / "docs" / "logo.png").read_bytes()
        entry_points = ConfigParser()
        entry_points.optionxform = str
        entry_points.read_string(
            wheel.read(
                next(path for path in paths if path.endswith(".dist-info/entry_points.txt"))
            ).decode("utf-8")
        )
        assert entry_points["console_scripts"]["reMarkableSync"] == "reMarkableSync:main"
