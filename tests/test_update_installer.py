"""Exercise installer updates without downloading or running release assets."""

import hashlib
import io
import json
import subprocess
import urllib.error
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from reMarkableSync import check_update, cli
from remarkablesync import update_checker, update_installer
from remarkablesync.__version__ import __repository__
from remarkablesync.update_checker import Release, UpdateError

_WINDOWS = "RemarkableSync-Setup-99.0.0.exe"
_MACOS = "reMarkableSync-macOS.dmg"
_TAG = "v99.0.0"
_INSTALLER = b"installer payload"
_DIGEST = hashlib.sha256(_INSTALLER).hexdigest()


def release_asset(name, payload):
    return {
        "name": name,
        "size": len(payload),
        "browser_download_url": f"{__repository__}/releases/download/{_TAG}/{name}",
    }


@pytest.fixture
def github(monkeypatch):
    payloads = {
        _WINDOWS: _INSTALLER,
        f"{_WINDOWS}.sha256": f"{_DIGEST} *{_WINDOWS}\n".encode(),
        _MACOS: _INSTALLER,
        f"{_MACOS}.sha256": _DIGEST.encode(),
    }
    release = Release(
        _TAG, "99.0.0", "Release notes", tuple(release_asset(*asset) for asset in payloads.items())
    )
    response = {
        "tag_name": release.tag,
        "body": release.notes,
        "assets": release.assets,
    }
    api = Mock(side_effect=lambda *args, **kwargs: io.BytesIO(json.dumps(response).encode()))
    opener = Mock()
    opener.open.side_effect = lambda url, **kwargs: io.BytesIO(payloads[url.rsplit("/", 1)[-1]])
    monkeypatch.setattr(update_checker.urllib.request, "urlopen", api)
    monkeypatch.setattr(update_installer.urllib.request, "build_opener", lambda *_: opener)
    monkeypatch.setattr(update_checker, "_write_cache", Mock())
    return release, api, opener, payloads


@pytest.fixture
def bundled(monkeypatch, tmp_path):
    monkeypatch.delenv("REMARKABLESYNC_DISABLE_UPDATE_INSTALL", raising=False)
    monkeypatch.setattr(update_installer, "bundled_platform", lambda: "win32")
    monkeypatch.setattr(update_installer.tempfile, "tempdir", str(tmp_path))
    windows, macos = Mock(), Mock()
    monkeypatch.setattr(update_installer, "_handoff_windows", windows)
    monkeypatch.setattr(update_installer, "_handoff_macos", macos)
    return windows, macos


@pytest.mark.parametrize(("target", "filename"), [("win32", _WINDOWS), ("darwin", _MACOS)])
def test_cli_reviews_then_downloads_the_matching_assets(
    github, bundled, monkeypatch, target, filename
):
    release, api, opener, _ = github
    windows, macos = bundled
    monkeypatch.setattr(update_installer, "bundled_platform", lambda: target)

    result = CliRunner().invoke(cli, ["check-update", "--install"], input="y\n")

    assert result.exit_code == 0, result.output
    assert "99.0.0" in result.output
    assert release.notes in result.output
    assert filename in result.output
    assert "pip install" not in result.output
    assert "SHA-256 verified" in result.output
    assert api.call_count == 1
    assert [call.args[0].rsplit("/", 1)[-1] for call in opener.open.call_args_list] == [
        f"{filename}.sha256",
        filename,
    ]
    if target == "win32":
        path, digest = windows.call_args.args
        assert digest == _DIGEST
        macos.assert_not_called()
    else:
        (path,) = macos.call_args.args
        windows.assert_not_called()
    assert path.read_bytes() == _INSTALLER


def test_declined_confirmation_does_not_download(github, bundled, tmp_path):
    _, _, opener, _ = github
    result = CliRunner().invoke(check_update, ["--install"], input="n\n")
    assert result.exit_code == 0
    assert "Update cancelled" in result.output
    opener.open.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_policy_allows_check_and_blocks_install(github, bundled, monkeypatch):
    _, _, opener, _ = github
    monkeypatch.setenv("REMARKABLESYNC_DISABLE_UPDATE_INSTALL", "1")
    runner = CliRunner()
    check = runner.invoke(check_update)
    assert check.exit_code == 0
    assert "Update available" in check.output
    assert "--install" not in check.output
    install = runner.invoke(check_update, ["--install"])
    assert install.exit_code == 1
    assert "disabled" in install.output
    opener.open.assert_not_called()


def test_explicit_check_reports_network_failure(github):
    _, api, _, _ = github
    api.side_effect = urllib.error.URLError("offline")
    result = CliRunner().invoke(check_update)
    assert result.exit_code == 1
    assert "HTTPS proxy" in result.output
    assert "latest version" not in result.output


@pytest.mark.parametrize(
    ("asset", "payload", "message"),
    [
        (_WINDOWS, b"short", "incomplete"),
        (_WINDOWS, b"!" * len(_INSTALLER), "SHA-256 does not match"),
        (f"{_WINDOWS}.sha256", b"x" * len(f"{_DIGEST} *{_WINDOWS}\n"), "invalid"),
    ],
)
def test_bad_download_removes_temporary_files(github, bundled, tmp_path, asset, payload, message):
    _, _, _, payloads = github
    payloads[asset] = payload

    result = CliRunner().invoke(check_update, ["--install"], input="y\n")

    assert result.exit_code == 1
    assert message in result.output
    bundled[0].assert_not_called()
    assert not list(tmp_path.iterdir())


def test_interrupted_download_removes_temporary_files(github, bundled, tmp_path):
    _, _, opener, payloads = github
    opener.open.side_effect = [io.BytesIO(payloads[f"{_WINDOWS}.sha256"]), KeyboardInterrupt]
    result = CliRunner().invoke(check_update, ["--install"], input="y\n")
    assert result.exit_code == 1
    assert "Aborted" in result.output
    bundled[0].assert_not_called()
    assert not list(tmp_path.iterdir())


def test_missing_checksum_prevents_download(github, bundled):
    release, api, opener, _ = github
    api.side_effect = None
    api.return_value = io.BytesIO(
        json.dumps({"tag_name": release.tag, "assets": release.assets[:1]}).encode()
    )
    result = CliRunner().invoke(check_update, ["--install"], input="y\n")
    assert result.exit_code == 1
    assert f"{_WINDOWS}.sha256" in result.output
    opener.open.assert_not_called()


def test_untrusted_redirect_is_rejected():
    with pytest.raises(UpdateError, match="untrusted"):
        update_installer._AssetRedirects().redirect_request(
            None, None, 302, "", {}, "https://github.com.example.org/installer"
        )


def test_windows_invalid_signature_prevents_launch(monkeypatch, tmp_path):
    monkeypatch.setattr(update_installer, "_windows_system_dlls", nullcontext)
    execute = Mock(side_effect=subprocess.CalledProcessError(1, "powershell"))
    launch = Mock()
    monkeypatch.setattr(update_installer.subprocess, "run", execute)
    monkeypatch.setattr(update_installer.subprocess, "Popen", launch)
    with pytest.raises(UpdateError, match="Authenticode"):
        update_installer._handoff_windows(tmp_path / _WINDOWS, _DIGEST)
    execute.assert_called_once()
    launch.assert_not_called()


def test_windows_launch_passes_verified_installer_and_parent_process(monkeypatch, tmp_path):
    monkeypatch.setattr(update_installer, "_windows_system_dlls", nullcontext)
    calls = Mock()
    calls.verify.return_value = subprocess.CompletedProcess([], 0, stdout="")
    monkeypatch.setattr(update_installer.subprocess, "run", calls.verify)
    monkeypatch.setattr(update_installer.subprocess, "Popen", calls.launch)
    monkeypatch.setattr(update_installer, "getpid", lambda: 42)
    path = tmp_path / _WINDOWS
    update_installer._handoff_windows(path, _DIGEST)
    assert [entry[0] for entry in calls.mock_calls] == ["verify", "launch"]
    env = calls.launch.call_args.kwargs["env"]
    assert env["RMS_UPDATE_PATH"] == str(path)
    assert env["RMS_UPDATE_PID"] == "42"
    assert env["RMS_UPDATE_SHA256"] == _DIGEST


def test_macos_invalid_app_signature_ejects_without_opening(monkeypatch, tmp_path):
    def command(args, **kwargs):
        if args[1] == "attach":
            (tmp_path / "image" / "RemarkableSync.app").mkdir()
        if "--deep" in args:
            raise subprocess.CalledProcessError(1, args)
        return subprocess.CompletedProcess(args, 0, stdout="")

    execute = Mock(side_effect=command)
    monkeypatch.setattr(update_installer.subprocess, "run", execute)
    with pytest.raises(UpdateError, match="application’s code signature"):
        update_installer._handoff_macos(tmp_path / _MACOS)
    commands = [call.args[0] for call in execute.call_args_list]
    assert commands[-1][:2] == ["/usr/bin/hdiutil", "detach"]
    assert all(args[0] != "/usr/bin/open" for args in commands)


def test_macos_opens_verified_mount_in_finder(monkeypatch, tmp_path):
    def command(args, **kwargs):
        if args[1] == "attach":
            (tmp_path / "image" / "RemarkableSync.app").mkdir()
        return subprocess.CompletedProcess(args, 0, stdout="Mach-O 64-bit executable arm64")

    execute = Mock(side_effect=command)
    monkeypatch.setattr(update_installer.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(update_installer.subprocess, "run", execute)
    update_installer._handoff_macos(tmp_path / _MACOS)
    commands = [call.args[0] for call in execute.call_args_list]
    assert any("--deep" in args for args in commands[:-1])
    assert commands[-1][0] == "/usr/bin/open"
    assert commands[-1][-1] == str(tmp_path / "image")
