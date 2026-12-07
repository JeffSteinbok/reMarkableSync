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
        check=True,
    )

    with tarfile.open(next(dist.glob("*.tar.gz"))) as sdist:
        paths = {name.partition("/")[2] for name in sdist.getnames()}
        assert not any(path == "tests" or path.startswith("tests/") for path in paths)
        assert "requirements-dev.txt" not in paths

    with ZipFile(next(dist.glob("*.whl"))) as wheel:
        paths = set(wheel.namelist())
        assert not any(path == "src.py" or path.startswith("src/") for path in paths)
        assert {"reMarkableSync.py", "remarkablesync/__init__.py"} <= paths
        assert wheel.read("remarkablesync/logo.png") == (root / "docs" / "logo.png").read_bytes()
        entry_points = ConfigParser()
        entry_points.optionxform = str
        entry_points.read_string(
            wheel.read(
                next(path for path in paths if path.endswith(".dist-info/entry_points.txt"))
            ).decode("utf-8")
        )
        assert entry_points["console_scripts"]["reMarkableSync"] == "reMarkableSync:main"
