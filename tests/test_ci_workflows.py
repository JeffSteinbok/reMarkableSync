"""Run the PR classifiers and required check scripts without GitHub credentials."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

GITHUB = Path(__file__).resolve().parents[1] / ".github"
CI = yaml.safe_load((GITHUB / "workflows/ci.yml").read_text(encoding="utf-8"))
BUILDS = yaml.safe_load((GITHUB / "workflows/build-executables.yml").read_text(encoding="utf-8"))
BASH = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="Ubuntu job")


def test_pr_triggers_and_cancellation_are_scoped_to_the_workflow_and_pr():
    assert set(BUILDS[True]) == {"pull_request", "workflow_dispatch"}
    assert set(CI[True]) == {"pull_request", "push"}
    for workflow in (CI, BUILDS):
        assert workflow[True]["pull_request"] == {"branches": ["main"]}
        assert workflow["permissions"] == {"contents": "read"}
        concurrency = workflow["concurrency"]
        assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
        assert concurrency["group"].endswith(
            "-${{ github.event_name }}-${{ github.event.pull_request.number || github.run_id }}"
        )
    assert CI["concurrency"]["group"] != BUILDS["concurrency"]["group"]


def test_pr_matrix_and_desktop_checks():
    matrix = CI["jobs"]["test"]["strategy"]["matrix"]
    assert matrix["python-version"] == ["3.11", "3.12", "3.13"]
    assert matrix["os"] == (
        "${{ fromJSON(github.event_name == 'push' && "
        """'["ubuntu-latest","macos-latest","windows-latest"]' || '["ubuntu-latest"]') }}"""
    )
    assert matrix["include"] == [
        {"os": "macos-latest", "python-version": "3.11"},
        {"os": "windows-latest", "python-version": "3.11"},
    ]
    required = BUILDS["jobs"]["required"]
    assert required["name"] == "${{ matrix.job }}"
    assert required["strategy"]["matrix"]["job"] == ["build-windows", "build-macos"]
    assert required["steps"][0]["env"]["RESULT"] == "${{ needs[matrix.job].result }}"
    for job in ("build-windows", "build-macos"):
        assert job in required["needs"]
        package = BUILDS["jobs"][job]
        assert package["needs"] == "classify"
        assert package["if"] == "needs.classify.outputs.build == 'true'"
        assert "secrets" not in str(package) and "environment" not in package
    for gate in (required, CI["jobs"]["ci-gate"]):
        assert gate["if"] == "always() && github.event_name == 'pull_request'"


def run_step(job, cwd, **env):
    return subprocess.run(
        ["bash", "-eo", "pipefail", "-c", job["steps"][-1]["run"]],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
    )


def git(repo, *args):
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            *args,
        ],
        cwd=repo,
        check=True,
    )


def commit(repo):
    git(repo, "add", "-A")
    git(repo, "commit", "--no-gpg-sign", "-qm", "test")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


@BASH
@pytest.mark.parametrize(
    "path,tests,build",
    [
        ("docs/guide.md", "false", "false"),
        ("remarkablesync/commands/sync_command.py", "true", "false"),
        ("remarkablesync/commands/watch_command.py", "true", "true"),
        ("remarkablesync/config.py", "true", "true"),
        ("remarkablesync/update_installer.py", "true", "true"),
        pytest.param("remarkablesync/old_config.py", "true", "true", id="advanced-base"),
        ("tests/test_app.py", "true", "false"),
        ("requirements-dev.txt", "true", "false"),
        ("release/pypi/requirements.txt", "true", "false"),
        ("requirements-build.txt", "true", "true"),
        ("requirements-constraints.txt", "true", "true"),
        ("requirements.txt", "true", "true"),
        ("release/windows-installer/setup.iss", "true", "true"),
        ("release/build_macos.sh", "true", "true"),
        (".github/actions/build-windows-zip/action.yml", "true", "true"),
        (".github/workflows/build-executables.yml", "true", "true"),
        ("remarkablesync/__version__.py", "false", "false"),
        ("mixed-bump", "true", "true"),
        ("renamed-spec", "true", "true"),
    ],
)
def test_classify_pr(tmp_path, path, tests, build):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    script = repo / ".github/scripts/release_version.py"
    script.parent.mkdir(parents=True)
    shutil.copyfile(GITHUB / "scripts/release_version.py", script)
    version = repo / "remarkablesync/__version__.py"
    version.parent.mkdir()
    version.write_text('__version__ = "1.0.0"\n')
    spec = repo / "release/test.spec"
    spec.parent.mkdir()
    spec.write_text("old")
    advanced_base = path == "remarkablesync/old_config.py"
    if advanced_base:
        (repo / path).write_text("old config")
    base = commit(repo)
    changed = repo / path
    changed.parent.mkdir(parents=True, exist_ok=True)
    if changed == version or path == "mixed-bump":
        version.write_text('__version__ = "1.0.1"\n')
        if path == "mixed-bump":
            changed.write_text("another edit")
    elif path == "renamed-spec":
        spec.rename(changed)
    else:
        changed.write_text("new")
    head = commit(repo)
    merged = head
    if advanced_base:
        # Main renamed the file while the PR edited it. Only the merge diff
        # touches the packaging input, so the PR diff alone would skip builds.
        git(repo, "checkout", "--detach", base)
        changed.rename(repo / "remarkablesync/config.py")
        base = commit(repo)
        git(repo, "merge", "--no-commit", "--no-ff", head)
        merged = commit(repo)
    output = tmp_path / "output"
    for job, expected in (
        (CI["jobs"]["changes"], f"full-ci={tests}"),
        (BUILDS["jobs"]["classify"], f"build={build}"),
    ):
        output.write_text("")
        result = run_step(
            job,
            repo,
            BASE_SHA=base,
            HEAD_SHA=head,
            GITHUB_SHA=merged,
            GITHUB_EVENT_NAME="pull_request",
            GITHUB_ACTOR="dependabot[bot]" if "requirements" in path else "contributor",
            GITHUB_OUTPUT=str(output),
            RUNNER_TEMP=str(tmp_path),
        )
        assert result.returncode == 0, result.stderr
        assert output.read_text().strip() == expected


@BASH
def test_manual_build_without_pr(tmp_path):
    output = tmp_path / "output"
    result = run_step(
        BUILDS["jobs"]["classify"],
        tmp_path,
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_OUTPUT=str(output),
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text().strip() == "build=true"


@BASH
@pytest.mark.parametrize(
    "classifier,required,result,passes",
    [
        ("success", "true", "success", True),
        ("success", "false", "skipped", True),
        ("failure", "false", "skipped", False),
        ("cancelled", "", "skipped", False),
        ("success", "", "skipped", False),
        ("success", "true", "skipped", False),
        ("success", "true", "failure", False),
        ("success", "true", "cancelled", False),
        ("success", "false", "failure", False),
    ],
)
def test_required_checks(tmp_path, classifier, required, result, passes):
    for job, env in (
        (BUILDS["jobs"]["required"], {"CLASSIFY": classifier, "BUILD": required, "RESULT": result}),
        (
            CI["jobs"]["ci-gate"],
            {
                "CHANGES_RESULT": classifier,
                "FULL_CI": required,
                "LINT": "skipped" if required == "false" else "success",
                "TEST": result,
            },
        ),
    ):
        step = run_step(job, tmp_path, **env)
        assert (step.returncode == 0) is passes, step.stdout + step.stderr
