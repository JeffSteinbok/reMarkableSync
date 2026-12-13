"""Guard the separation between stable releases and portable ZIP prereleases."""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


RELEASE = workflow("release.yml")
JOBS = RELEASE["jobs"]
BUILD = JOBS["build-prerelease-zips"]
DRAFT = JOBS["create-zip-prerelease"]
ARCHIVES = ["reMarkableSync-Windows.zip", "reMarkableSync-macOS.zip"]


def test_only_explicit_zip_dispatch_can_skip_signing():
    # PyYAML parses the unquoted YAML key "on" as True.
    mode = RELEASE[True]["workflow_dispatch"]["inputs"]["zip_prerelease"]
    assert mode["type"] == "boolean" and mode["default"] is False
    for job in ("check-macos-credentials", "build-macos"):
        assert JOBS[job]["environment"] == "macos-release"
        assert "!inputs.zip_prerelease" in JOBS[job]["if"]
        assert any("release/sign_macos.sh" in s.get("run", "") for s in JOBS[job]["steps"])
    for job in ("build-windows", "create-release"):
        assert JOBS[job]["if"] == "${{ !inputs.zip_prerelease }}"

    bump = JOBS["bump-version"]
    assert bump["needs"] == ["lint", "test", "check-macos-credentials"]
    assert " ".join(bump["if"].split()) == (
        "!cancelled() && github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' && "
        "needs.lint.result == 'success' && needs.test.result == 'success' && "
        "((inputs.zip_prerelease && needs.check-macos-credentials.result == 'skipped') || "
        "(!inputs.zip_prerelease && needs.check-macos-credentials.result == 'success'))"
    )
    assert any("git push --atomic --force-with-lease" in s.get("run", "") for s in bump["steps"])
    stable = JOBS["create-release"]
    assert set(stable["needs"]) == {"bump-version", "build-windows", "build-macos"}
    assert stable["steps"][-1]["with"]["prerelease"] is False


def test_portable_jobs_require_both_tested_zips_without_signing():
    for job in (BUILD, DRAFT):
        assert "environment" not in job
        assert "secrets." not in str(job)
        assert (
            "!cancelled() && inputs.zip_prerelease && needs.bump-version.result == 'success'"
            in job["if"]
        )
    assert "needs.build-prerelease-zips.result == 'success'" in DRAFT["if"]
    assert BUILD["permissions"] == {"contents": "read"}
    assert BUILD["strategy"]["matrix"]["include"] == [
        {"os": "windows-latest", "platform": "Windows"},
        {"os": "macos-latest", "platform": "macOS"},
    ]
    steps = BUILD["steps"]
    assert steps[0]["with"]["ref"] == "refs/tags/v${{ needs.bump-version.outputs.new_version }}"
    assert steps[1]["env"]["RELEASE_COMMIT"] == "${{ needs.bump-version.outputs.release_commit }}"
    assert 'test "$(git rev-parse HEAD)" = "$RELEASE_COMMIT"' in steps[1]["run"]
    for platform in ("Windows", "macOS"):
        action = f"./.github/actions/build-{platform.lower()}-zip"
        [package] = [s for s in steps if s.get("uses") == action]
        assert package["if"] == f"runner.os == '{platform}'"
        assert steps.index(package) < len(steps) - 2
    assert steps[-1]["with"]["path"].splitlines() == [
        "reMarkableSync-${{ matrix.platform }}.zip",
        "reMarkableSync-${{ matrix.platform }}.zip.sha256",
    ]
    assert [s["with"]["name"] for s in DRAFT["steps"][:-1]] == [
        "portable-Windows",
        "portable-macOS",
    ]


def test_prereleases_stay_off_package_managers():
    publish = workflow("publish-pypi.yml")["jobs"]["publish"]
    assert publish["if"] == "${{ !github.event.release.prerelease }}"
    brew = workflow("update-homebrew.yml")["jobs"]["update-formula"]
    assert (
        brew["if"]
        == "${{ github.event_name == 'workflow_dispatch' || !github.event.release.prerelease }}"
    )
    assert ".isPrerelease == false" in brew["steps"][0]["run"]


@pytest.mark.skipif(
    os.name == "nt" or any(shutil.which(tool) is None for tool in ("bash", "sha256sum", "cmp")),
    reason="The release job uses Bash and sha256sum on Ubuntu",
)
@pytest.mark.parametrize("damage", [None, "missing", "modified", "wrong-name", "extra-line"])
def test_only_verified_assets_reach_prerelease_draft(tmp_path, damage):
    checksum = BUILD["steps"][-2]["run"]
    for name in ARCHIVES:
        archive = tmp_path / name
        archive.write_bytes(name.encode())
        subprocess.run(
            [sys.executable, "-c", checksum],
            cwd=tmp_path,
            env={**os.environ, "ARCHIVE": name},
            check=True,
        )
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        sidecar = tmp_path / f"{name}.sha256"
        assert sidecar.read_bytes() == f"{digest}  {name}\n".encode()

    (tmp_path / "extra.exe").touch()
    if damage == "missing":
        (tmp_path / f"{ARCHIVES[0]}.sha256").unlink()
    elif damage == "modified":
        archive.write_bytes(b"tampered")
    elif damage == "wrong-name":
        sidecar.write_text(f"{digest}  other.zip\n")
    elif damage == "extra-line":
        sidecar.write_text(sidecar.read_text() + "\n")

    step = DRAFT["steps"][-1]
    notes = step["env"]["NOTES"]
    assert "not notarized" in notes and "may block" in notes
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", 'gh() { printf "%s\\0" "$@" > args; }\n' + step["run"]],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "TAG": "v4.0.0",
            "GITHUB_REPOSITORY": "owner/repo",
            "NOTES": notes,
        },
        capture_output=True,
        text=True,
    )
    args = tmp_path / "args"
    if damage:
        assert result.returncode != 0
        assert not args.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert args.read_bytes().decode().split("\0")[:-1] == [
            "release",
            "create",
            "v4.0.0",
            "--repo",
            "owner/repo",
            "--verify-tag",
            "--draft",
            "--prerelease",
            "--latest=false",
            "--title",
            "Portable ZIP prerelease v4.0.0",
            "--notes",
            notes,
            ARCHIVES[0],
            ARCHIVES[0] + ".sha256",
            ARCHIVES[1],
            ARCHIVES[1] + ".sha256",
        ]
