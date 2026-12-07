"""Check CLI examples without starting a sync or touching a tablet."""

import re
import shlex
from pathlib import Path

import pytest
from click.testing import CliRunner

from reMarkableSync import cli

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = ("README.md", "docs/debug-logs.md")


@pytest.mark.parametrize("filename", DOCUMENTS)
def test_documented_commands_accept_help(filename):
    document = (ROOT / filename).read_text(encoding="utf-8")
    blocks = re.findall(r"```bash\n(.*?)\n```", document, re.DOTALL)
    commands = [
        line
        for block in blocks
        for line in block.splitlines()
        if line.split(maxsplit=1)[:1] == ["reMarkableSync"]
    ]
    assert commands, f"No CLI examples found in {filename}"

    runner = CliRunner()
    for command in commands:
        _, *args = shlex.split(command, comments=True)
        if "--help" not in args:
            args.append("--help")
        result = runner.invoke(cli, args)
        assert result.exit_code == 0, f"{filename}: {command}\n{result.output}"
        assert "Usage:" in result.output, f"{filename}: {command}\n{result.output}"
