"""Exercise installer updates without downloading or running release assets."""

import base64
import hashlib
import io
import json
import plistlib
import subprocess
import urllib.error
from contextlib import nullcontext
from pathlib import Path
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
_TEAM = "ABCDE12345"
_PUBLISHER = "C" * 64
_VERSION = "99.0.0"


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
    build_opener = Mock(return_value=opener)
    monkeypatch.setattr(update_installer.urllib.request, "build_opener", build_opener)
    monkeypatch.setattr(update_checker, "_write_cache", Mock())
    return release, api, opener, payloads


@pytest.fixture
def bundled(monkeypatch, tmp_path):
    monkeypatch.delenv("REMARKABLESYNC_DISABLE_UPDATE_INSTALL", raising=False)
    monkeypatch.setattr(update_installer, "bundled_platform", lambda: "win32")
    monkeypatch.setattr(
        update_installer, "_UPDATE_SIGNER_PINS", {"win32": _PUBLISHER, "darwin": _TEAM}
    )
    monkeypatch.setattr(update_installer.tempfile, "tempdir", str(tmp_path))
    windows, macos = Mock(), Mock()
    monkeypatch.setattr(update_installer, "_handoff_windows", windows)
    monkeypatch.setattr(update_installer, "_handoff_macos", macos)
    return windows, macos


@pytest.fixture
def windows_mount_check(monkeypatch):
    # Windows Python 3.11 cannot perform mount checks.
    monkeypatch.setattr(Path, "is_mount", Mock(side_effect=NotImplementedError))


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
    factory = update_installer.urllib.request.build_opener
    factory.assert_called_once()
    (redirect_handler,) = factory.call_args.args
    assert isinstance(redirect_handler, update_installer._AssetRedirects)
    assert [call.args[0].rsplit("/", 1)[-1] for call in opener.open.call_args_list] == [
        f"{filename}.sha256",
        filename,
    ]
    if target == "win32":
        path, digest, signer, version = windows.call_args.args
        assert digest == _DIGEST
        assert signer == _PUBLISHER
        macos.assert_not_called()
    else:
        path, signer, version = macos.call_args.args
        assert signer == _TEAM
        windows.assert_not_called()
    assert path.read_bytes() == _INSTALLER
    assert version == _VERSION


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


def test_unconfigured_signer_allows_check_and_blocks_install(github, bundled, monkeypatch):
    _, _, opener, _ = github
    monkeypatch.setitem(update_installer._UPDATE_SIGNER_PINS, "win32", None)
    runner = CliRunner()
    assert "Update available" in runner.invoke(check_update).output
    install = runner.invoke(check_update, ["--install"], input="y\n")
    assert install.exit_code == 1
    assert "until the release signer is configured" in install.output
    opener.open.assert_not_called()


@pytest.mark.parametrize("version", ["98.0.0", "99.0", "99.0.0"])
def test_installer_release_must_be_newer(github, bundled, monkeypatch, version):
    release, _, opener, _ = github
    monkeypatch.setattr(update_installer, "__version__", _VERSION)
    with pytest.raises(UpdateError, match="newer than the running version"):
        update_installer.install_release(Release(f"v{version}", version, "", release.assets))
    opener.open.assert_not_called()


def test_explicit_check_reports_network_failure(github):
    _, api, _, _ = github
    api.side_effect = urllib.error.URLError("offline")
    result = CliRunner().invoke(check_update)
    assert result.exit_code == 1
    assert "HTTPS proxy" in result.output
    assert "latest version" not in result.output


@pytest.mark.usefixtures("windows_mount_check")
@pytest.mark.parametrize(
    ("asset", "payload", "message"),
    [
        (_WINDOWS, b"short", "incomplete"),
        (_WINDOWS, _INSTALLER + b"extra", "exceeded the published size"),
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


@pytest.mark.usefixtures("windows_mount_check")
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


@pytest.mark.parametrize(
    "url",
    [
        f"https://github.com.example.org/JeffSteinbok/reMarkableSync/releases/download/{_TAG}/{_WINDOWS}",
        f"https://github.com/other/reMarkableSync/releases/download/{_TAG}/{_WINDOWS}",
        f"{__repository__}/releases/download/v98.0.0/{_WINDOWS}",
        f"{__repository__}/releases/download/{_TAG}/{_WINDOWS}?download=1",
        f"{__repository__}/releases/download/{_TAG}/{_WINDOWS}#file",
        f"{__repository__.replace('https:', 'http:')}/releases/download/{_TAG}/{_WINDOWS}",
    ],
)
def test_asset_rejects_unexpected_url(url):
    asset = {**release_asset(_WINDOWS, _INSTALLER), "browser_download_url": url}
    with pytest.raises(UpdateError, match="download URL"):
        update_installer._asset(Release(_TAG, _VERSION, "", (asset,)), _WINDOWS)


def test_oversize_checksum_is_rejected_before_download(github, tmp_path):
    _, _, opener, _ = github
    with pytest.raises(UpdateError, match="checksum file is too large"):
        update_installer._download(tmp_path / _WINDOWS, ("installer", 12), ("sidecar", 4097))
    opener.open.assert_not_called()


def test_windows_invalid_signature_prevents_launch(monkeypatch, tmp_path):
    monkeypatch.setattr(update_installer, "_windows_system_dlls", nullcontext)
    execute = Mock(side_effect=subprocess.CalledProcessError(1, "powershell"))
    launch = Mock()
    monkeypatch.setattr(update_installer.subprocess, "run", execute)
    monkeypatch.setattr(update_installer.subprocess, "Popen", launch)
    with pytest.raises(UpdateError, match="Authenticode"):
        update_installer._handoff_windows(tmp_path / _WINDOWS, _DIGEST, _PUBLISHER, _VERSION)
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
    update_installer._handoff_windows(path, _DIGEST, _PUBLISHER, _VERSION)
    assert [entry[0] for entry in calls.mock_calls] == ["verify", "launch"]
    env = calls.launch.call_args.kwargs["env"]
    assert env["RMS_UPDATE_PATH"] == str(path)
    assert env["RMS_UPDATE_PID"] == "42"
    assert env["RMS_UPDATE_SHA256"] == _DIGEST
    assert env["RMS_UPDATE_SIGNER"] == _PUBLISHER
    assert env["RMS_UPDATE_VERSION"] == _VERSION
    assert calls.verify.call_args.kwargs["env"] == env
    verify_script, launch_script = (
        base64.b64decode(call.call_args.args[0][-1]).decode("utf-16-le")
        for call in (calls.verify, calls.launch)
    )
    for script in (verify_script, launch_script):
        assert "$signature.SignerCertificate.RawData" in script
        assert "$fingerprint -ne $env:RMS_UPDATE_SIGNER" in script
        assert ".ProductVersion" in script
        assert "$version -cne $env:RMS_UPDATE_VERSION" in script
    assert launch_script.index("    Assert-UpdateIdentity") < launch_script.index("Start-Process")


@pytest.mark.parametrize("tool", ["/usr/bin/codesign", "/usr/sbin/spctl"])
def test_macos_invalid_dmg_signature_prevents_mount(monkeypatch, tmp_path, tool):
    def command(args, **kwargs):
        if args[0] == tool:
            raise subprocess.CalledProcessError(1, args)
        return subprocess.CompletedProcess(args, 0, stdout="")

    execute = Mock(side_effect=command)
    monkeypatch.setattr(update_installer.subprocess, "run", execute)
    with pytest.raises(UpdateError, match="disk image’s trusted signature"):
        update_installer._handoff_macos(tmp_path / _MACOS, _TEAM, _VERSION)
    assert all(call.args[0][0] != "/usr/bin/hdiutil" for call in execute.call_args_list)


def test_macos_wrong_team_prevents_mount(monkeypatch, tmp_path):
    def command(args, **kwargs):
        assert args[0] == "/usr/bin/codesign"
        requirement = args[args.index("-R") + 1]
        assert f'certificate leaf[subject.OU] = "{_TEAM}"' in requirement
        signed_team = "OTHER12345"
        if f'"{signed_team}"' not in requirement:
            raise subprocess.CalledProcessError(1, args)
        return subprocess.CompletedProcess(args, 0, stdout="")

    execute = Mock(side_effect=command)
    monkeypatch.setattr(update_installer.subprocess, "run", execute)
    with pytest.raises(UpdateError, match="trusted signature"):
        update_installer._handoff_macos(tmp_path / _MACOS, _TEAM, _VERSION)
    execute.assert_called_once()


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
        update_installer._handoff_macos(tmp_path / _MACOS, _TEAM, _VERSION)
    commands = [call.args[0] for call in execute.call_args_list]
    assert commands[-1][:2] == ["/usr/bin/hdiutil", "detach"]
    assert all(args[0] != "/usr/bin/open" for args in commands)


@pytest.mark.parametrize(
    ("version", "architecture", "error"),
    [
        (_VERSION, "arm64", None),
        ("98.0.0", "arm64", "version does not match"),
        (_VERSION, "x86_64", "incompatible"),
    ],
)
def test_macos_handoff_checks_app_metadata(monkeypatch, tmp_path, version, architecture, error):
    def command(args, **kwargs):
        if args[1] == "attach":
            contents = tmp_path / "image" / "RemarkableSync.app" / "Contents"
            contents.mkdir(parents=True)
            (contents / "Info.plist").write_bytes(
                plistlib.dumps({"CFBundleShortVersionString": version})
            )
        return subprocess.CompletedProcess(
            args, 0, stdout=f"Mach-O 64-bit executable {architecture}"
        )

    execute = Mock(side_effect=command)
    monkeypatch.setattr(update_installer.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(update_installer.subprocess, "run", execute)
    if error:
        with pytest.raises(UpdateError, match=error):
            update_installer._handoff_macos(tmp_path / _MACOS, _TEAM, _VERSION)
    else:
        update_installer._handoff_macos(tmp_path / _MACOS, _TEAM, _VERSION)
    commands = [call.args[0] for call in execute.call_args_list]
    app_check = next(args for args in commands if "-R" in args and args[-1].endswith(".app"))
    requirement = app_check[app_check.index("-R") + 1]
    assert f'certificate leaf[subject.OU] = "{_TEAM}"' in requirement
    assert 'identifier "com.remarkablesync.app"' in requirement
    if error:
        assert commands[-1][:2] == ["/usr/bin/hdiutil", "detach"]
        assert all(args[0] != "/usr/bin/open" for args in commands)
        return
    assert commands[-1][0] == "/usr/bin/open"
    assert commands[-1][-1] == str(tmp_path / "image")
