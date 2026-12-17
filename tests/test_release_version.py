"""Exercise version-bump classification with real committed diffs, without a GitHub token."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "release_version.py"
spec = importlib.util.spec_from_file_location("release_version", SCRIPT)
release_version = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_version)

git = release_version.git
VERSION_FILE = release_version.VERSION_FILE
REPO = "JeffSteinbok/reMarkableSync"


def commit():
    git("add", "-A")
    git("commit", "-qm", "test")
    return git("rev-parse", "HEAD").decode().strip()


def set_version(version, extra=""):
    Path(VERSION_FILE).write_text(
        f'"""Version."""\n\n__version__ = "{version}"\n{extra}', encoding="utf-8"
    )


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    git("config", "commit.gpgsign", "false")
    Path(VERSION_FILE).parent.mkdir(parents=True)
    set_version("1.2.3")
    return commit()


@pytest.mark.parametrize("new", ["1.2.4", "1.3.0", "2.0.0"])
def test_only_an_exact_bump_is_fast(base, new):
    set_version(new)
    commit()
    assert release_version.exact_bump(base) == new


def test_other_changes_need_full_ci(base):
    Path("app.py").write_text("x = 1\n")
    commit()
    assert release_version.exact_bump(base) == ""
    set_version("1.2.4")
    commit()
    assert release_version.exact_bump(base) == ""


def test_extra_edits_in_the_version_file_need_full_ci(base):
    set_version("1.2.4", extra="import os\n")
    commit()
    assert release_version.exact_bump(base) == ""


def test_mode_change_needs_full_ci(base):
    set_version("1.2.4")
    git("add", "-A")
    git("update-index", "--chmod=+x", VERSION_FILE)
    git("commit", "-qm", "test")
    assert release_version.exact_bump(base) == ""


def test_no_diff_new_branch_and_downgrade_need_full_ci(base):
    assert release_version.exact_bump(base) == ""
    assert release_version.exact_bump("") == ""
    assert release_version.exact_bump("0" * 40) == ""
    set_version("1.2.2")
    commit()
    assert release_version.exact_bump(base) == ""


@pytest.mark.parametrize("version", ["1.2", "v1.2.4", "1.2.4-rc", "01.2.4"])
def test_invalid_versions_fail_validation(base, version):
    set_version(version)
    commit()
    with pytest.raises(ValueError):
        release_version.exact_bump(base)


def test_bump_command_updates_only_the_version(base):
    result = subprocess.run(
        ["python", str(SCRIPT), "bump", "minor"], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "1.3.0"
    commit()
    assert release_version.exact_bump(base) == "1.3.0"


def test_publish_requires_merged_release_pr_and_exact_checkout(base):
    set_version("1.2.4")
    sha = commit()
    pr = {
        "merged_at": "2026-01-01T00:00:00Z",
        "merge_commit_sha": sha,
        "base": {"ref": "main"},
        "head": {"ref": "release/1.2.4", "repo": {"full_name": REPO}},
    }
    assert release_version.verify_release(REPO, sha, "1.2.4", [pr]) == "release"
    prerelease = {**pr, "head": {**pr["head"], "ref": "prerelease/1.2.4"}}
    assert release_version.verify_release(REPO, sha, "1.2.4", [prerelease]) == "prerelease"
    for change in [
        {"merged_at": None},
        {"merge_commit_sha": base},
        {"base": {"ref": "develop"}},
        {"head": {**pr["head"], "ref": "release/1.2.5"}},
        {"head": {**pr["head"], "ref": "feature/1.2.4"}},
        {"head": {**pr["head"], "repo": {"full_name": "other/fork"}}},
    ]:
        with pytest.raises(ValueError):
            release_version.verify_release(REPO, sha, "1.2.4", [{**pr, **change}])
    with pytest.raises(ValueError):
        release_version.verify_release(REPO, sha, "1.2.5", [pr])


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def test_release_automation_only_opens_a_pull_request():
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "refs/heads/$BRANCH" in text
    assert "VERSION_BUMP" not in text
    assert "HEAD:refs/heads/main" not in text and "--tags" not in text


def test_publish_release_tags_only_a_verified_merge():
    text = (WORKFLOWS / "publish-release.yml").read_text(encoding="utf-8")
    assert "VERSION_BUMP" not in text
    assert 'release_version.py" verify' in text
    assert "tag-release" in text and "refs/tags/$TAG" in text
