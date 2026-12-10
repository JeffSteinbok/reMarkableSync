"""Opt-in installation of verified GitHub Release assets."""

import base64
import ctypes
import hashlib
import platform
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.request
from contextlib import contextmanager, suppress
from http.client import HTTPException, IncompleteRead
from os import environ, getpid
from pathlib import Path
from urllib.parse import urlsplit
from xml.parsers.expat import ExpatError

import click

from remarkablesync.__version__ import __repository__, __version__
from remarkablesync.config import is_macos_app
from remarkablesync.update_checker import Release, UpdateError, _parse_version

_INSTALL_POLICY = "REMARKABLESYNC_DISABLE_UPDATE_INSTALL"
_DOWNLOAD_TIMEOUT = 30
# Set these pins when issue #41 establishes the release signing identities.
_UPDATE_SIGNER_PINS: dict[str, str | None] = {
    "darwin": None,  # Developer ID Team ID
    "win32": None,  # SHA-256 fingerprint of the Authenticode leaf certificate
}
_ASSET_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
# Developer ID Application signing requirement documented by Apple in TN3127.
_MACOS_DEVELOPER_ID = (
    "anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists "
    "and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
)
_WINDOWS_SIGNATURE = r"""
$ErrorActionPreference = 'Stop'
function Assert-UpdateIdentity {
    $signature = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $env:RMS_UPDATE_PATH
    if ($signature.Status -ne 'Valid') {
        throw 'Installer Authenticode verification failed.'
    }
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $fingerprint = [BitConverter]::ToString($sha256.ComputeHash($signature.SignerCertificate.RawData)).Replace('-', '')
    } finally {
        $sha256.Dispose()
    }
    if ($fingerprint -ne $env:RMS_UPDATE_SIGNER) {
        throw 'Installer Authenticode publisher does not match the configured signer.'
    }
    # Issue #43 (PR #158): textual ProductVersion must match the release tag with
    # its optional leading 'v' removed. Keep the tag's exact numeric components
    # (e.g. '1.2.3' for 'v1.2.3'), with no fourth component or suffix.
    $version = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($env:RMS_UPDATE_PATH).ProductVersion
    if ($version -cne $env:RMS_UPDATE_VERSION) {
        throw 'Installer product version does not match the release version.'
    }
}
"""
_WINDOWS_INSTALL = r"""
$ErrorActionPreference = 'Stop'
$failure = $null
$temp = [System.IO.Path]::GetDirectoryName($env:RMS_UPDATE_PATH)
$backup = Join-Path $temp 'previous-version'
$setupStarted = $false
try {
    Write-Host 'Waiting for reMarkableSync to exit...'
    $app = Get-Process -Id $env:RMS_UPDATE_PID -ErrorAction SilentlyContinue
    if ($app -and -not $app.WaitForExit(30000)) {
        throw 'Close reMarkableSync and run the update again.'
    }
    if (Get-Process -Name RemarkableSync -ErrorAction SilentlyContinue) {
        throw 'Close other reMarkableSync instances and run the update again.'
    }
    $hash = Microsoft.PowerShell.Utility\Get-FileHash -Algorithm SHA256 -LiteralPath $env:RMS_UPDATE_PATH
    if ($hash.Hash -ne $env:RMS_UPDATE_SHA256) {
        throw 'Installer SHA-256 verification failed.'
    }
    Assert-UpdateIdentity
    # The shipped Windows bundle is a PyInstaller executable plus its _internal directory.
    # Keep a runnable copy in case Setup fails after it starts replacing files.
    Write-Host 'Saving a recovery copy of the existing application...'
    $runtime = Join-Path ([System.IO.Path]::GetDirectoryName($env:RMS_UPDATE_EXE)) '_internal'
    New-Item -ItemType Directory -Path $backup | Out-Null
    Copy-Item -LiteralPath $env:RMS_UPDATE_EXE -Destination $backup
    Copy-Item -LiteralPath $runtime -Destination $backup -Recurse
    $setupStarted = $true
    $installer = Start-Process -FilePath $env:RMS_UPDATE_PATH -Wait -PassThru
    if ($installer.ExitCode -ne 0) {
        throw "Setup was cancelled or failed (exit code $($installer.ExitCode)). Close other reMarkableSync instances before retrying."
    }
} catch {
    $failure = $_.Exception.Message
} finally {
    Remove-Item -LiteralPath $env:RMS_UPDATE_PATH -Force -ErrorAction SilentlyContinue
    if ($setupStarted -and $failure) {
        $recoveryExe = Join-Path $backup ([System.IO.Path]::GetFileName($env:RMS_UPDATE_EXE))
        Write-Host "The previous application can be run from: $recoveryExe"
    } else {
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}
if ($failure) {
    Write-Host $failure
    Read-Host 'Press Enter to close this window'
    exit 1
}
"""


def installation_enabled() -> bool:
    return environ.get(_INSTALL_POLICY, "").strip().lower() not in {"1", "true", "yes", "on"}


def bundled_platform() -> str | None:
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        return "win32"
    if is_macos_app():
        return "darwin"
    return None


def _verify_asset_host(url: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc not in _ASSET_HOSTS or parsed.fragment:
        raise UpdateError("GitHub returned an untrusted installer download URL.")


class _AssetRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _verify_asset_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _asset(release: Release, name: str) -> tuple[str, int]:
    matches = [asset for asset in release.assets if asset.get("name") == name]
    if len(matches) != 1:
        raise UpdateError(f"Release {release.tag} must publish exactly one {name}.")
    url = matches[0].get("browser_download_url")
    size = matches[0].get("size")
    if not isinstance(url, str) or type(size) is not int or size <= 0:
        raise UpdateError(f"GitHub returned invalid metadata for {name}.")

    expected_url = f"{__repository__}/releases/download/{release.tag}/{name}"
    _verify_asset_host(url)
    # GitHub repository paths are case-insensitive. The release tag and filename are exact.
    prefix, _, suffix = url.partition("/releases/download/")
    expected_prefix, _, expected_suffix = expected_url.partition("/releases/download/")
    if prefix.lower() != expected_prefix.lower() or suffix != expected_suffix:
        raise UpdateError(f"GitHub returned an unexpected download URL for {name}.")
    return url, size


def _download(path: Path, asset: tuple[str, int], checksum: tuple[str, int]) -> str:
    url, size = asset
    checksum_url, checksum_size = checksum
    opener = urllib.request.build_opener(_AssetRedirects())
    if checksum_size > 4096:
        raise UpdateError("The published SHA-256 checksum file is too large.")
    try:
        with opener.open(checksum_url, timeout=_DOWNLOAD_TIMEOUT) as response:
            published = response.read(checksum_size + 1)
        if len(published) != checksum_size:
            raise UpdateError("The checksum download was incomplete.")
        match = re.fullmatch(rb"([0-9a-fA-F]{64})(?: [ *](.+))?\r?\n?", published)
        if not match or match[2] not in {None, path.name.encode("ascii")}:
            raise UpdateError("The published SHA-256 checksum file is invalid.")

        expected = match[1].decode("ascii").lower()
        digest = hashlib.sha256()
        received = 0
        click.echo(f"Downloading {path.name} ({size:,} bytes)...")
        with (
            opener.open(url, timeout=_DOWNLOAD_TIMEOUT) as response,
            path.open("xb") as output,
            click.progressbar(length=size, label="Downloading installer") as progress,
        ):
            while chunk := response.read(256 * 1024):
                received += len(chunk)
                if received > size:
                    raise UpdateError("Installer download exceeded the published size.")
                output.write(chunk)
                digest.update(chunk)
                progress.update(len(chunk))
        if received != size:
            raise UpdateError("Installer download was incomplete. Retry the update.")
        if digest.hexdigest() != expected:
            raise UpdateError("Installer SHA-256 does not match the published checksum.")
        return expected
    except IncompleteRead as exc:
        raise UpdateError("The download was incomplete. Retry the update.") from exc
    except (urllib.error.URLError, HTTPException, TimeoutError) as exc:
        raise UpdateError(
            "Could not download the release from GitHub. Check your connection, HTTPS proxy "
            "or organization’s GitHub access and try again."
        ) from exc
    except OSError as exc:
        raise UpdateError(
            "Could not save the installer. Check available temporary disk space."
        ) from exc


def _verify(command: list[str], message: str, *, env: dict[str, str] | None = None) -> str:
    try:
        return subprocess.run(
            command, check=True, capture_output=True, text=True, timeout=120, env=env
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(message) from exc


def _powershell(script: str, *, interactive: bool = False) -> list[str]:
    executable = Path(environ.get("SystemRoot", r"C:\Windows"))
    executable /= "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = [str(executable), "-NoProfile"]
    if not interactive:
        command.append("-NonInteractive")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return command + ["-EncodedCommand", encoded]


@contextmanager
def _windows_system_dlls():
    # PyInstaller sets a process-wide DLL search directory for bundled DLLs.
    # Clear it while starting native tools so their children use system DLLs.
    kernel32 = ctypes.windll.kernel32
    if not kernel32.SetDllDirectoryW(None):
        raise UpdateError("Could not prepare Windows system tools for the installer.")
    try:
        yield
    finally:
        kernel32.SetDllDirectoryW(ctypes.c_wchar_p(getattr(sys, "_MEIPASS", None)))


def _handoff_windows(path: Path, digest: str, signer: str, version: str) -> None:
    env = {
        **environ,
        "RMS_UPDATE_EXE": sys.executable,
        "RMS_UPDATE_PATH": str(path),
        "RMS_UPDATE_PID": str(getpid()),
        "RMS_UPDATE_SHA256": digest,
        "RMS_UPDATE_SIGNER": signer,
        "RMS_UPDATE_VERSION": version,
    }
    with _windows_system_dlls():
        _verify(
            _powershell(_WINDOWS_SIGNATURE + "\nAssert-UpdateIdentity"),
            "Windows could not verify the installer’s Authenticode signature, publisher "
            "or product version.",
            env=env,
        )
        click.echo("The Windows setup wizard will open after this command exits.")
        subprocess.Popen(
            _powershell(_WINDOWS_SIGNATURE + _WINDOWS_INSTALL, interactive=True),
            cwd=Path(environ.get("SystemRoot", r"C:\Windows")) / "System32",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )


def _handoff_macos(path: Path, signer: str, version: str) -> None:
    requirement = f'{_MACOS_DEVELOPER_ID} and certificate leaf[subject.OU] = "{signer}"'
    signature_error = "macOS could not verify the disk image’s trusted signature."
    _verify(
        ["/usr/bin/codesign", "--verify", "--strict", "-R", requirement, str(path)],
        signature_error,
    )
    _verify(
        [
            "/usr/sbin/spctl",
            "--assess",
            "--type",
            "open",
            "--context",
            "context:primary-signature",
            str(path),
        ],
        signature_error,
    )
    mount = path.parent / "image"
    mount.mkdir()
    attached = False
    opened = False
    try:
        _verify(
            [
                "/usr/bin/hdiutil",
                "attach",
                "-readonly",
                "-nobrowse",
                "-noautoopen",
                "-mountpoint",
                str(mount),
                str(path),
            ],
            "Could not mount the verified macOS disk image.",
        )
        attached = True
        app = mount / "RemarkableSync.app"
        if not app.is_dir() or app.is_symlink():
            raise UpdateError("The macOS disk image does not contain RemarkableSync.app.")
        app_signature_error = "macOS could not verify the application’s code signature."
        _verify(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)],
            app_signature_error,
        )
        _verify(
            [
                "/usr/bin/codesign",
                "--verify",
                "--strict",
                "-R",
                f'{requirement} and identifier "com.remarkablesync.app"',
                str(app),
            ],
            app_signature_error,
        )
        _verify(
            ["/usr/sbin/spctl", "--assess", "--type", "execute", str(app)],
            "macOS did not accept the application’s signature under Gatekeeper policy.",
        )
        try:
            with (app / "Contents" / "Info.plist").open("rb") as info:
                metadata = plistlib.load(info)
        except (OSError, ValueError, ExpatError, plistlib.InvalidFileException) as exc:
            raise UpdateError("Could not read the macOS app version.") from exc
        if not isinstance(metadata, dict) or metadata.get("CFBundleShortVersionString") != version:
            raise UpdateError("The macOS app version does not match the release version.")
        binary = app / "Contents" / "MacOS" / "RemarkableSync"
        binary_info = _verify(
            ["/usr/bin/file", "-b", str(binary)], "Could not identify the macOS app architecture."
        )
        if not re.search(rf"\b{re.escape(platform.machine())}\b", binary_info):
            raise UpdateError("The macOS update is incompatible with this app’s architecture.")
        _verify(
            ["/usr/bin/open", "-a", "/System/Library/CoreServices/Finder.app", str(mount)],
            "Could not open the verified disk image in Finder.",
        )
        opened = True
    finally:
        try:
            if not opened and (attached or mount.is_mount()):
                _verify(
                    ["/usr/bin/hdiutil", "detach", str(mount)],
                    f"Could not eject the update disk image at {mount}. Eject it before retrying.",
                )
        except (OSError, UpdateError) as exc:
            click.echo(str(exc), err=True)
    click.echo(
        "After this command exits, quit any running reMarkableSync app. "
        "Keep a copy of the current app, then use Finder to install RemarkableSync.app "
        "from the disk image."
    )
    click.echo(
        f"To eject the disk image in Terminal, run: hdiutil detach {shlex.quote(str(mount))}"
    )
    click.echo(f"After ejecting the disk image, you can delete the download at {path}.")


def install_release(release: Release) -> None:
    if not installation_enabled():
        raise UpdateError(f"Installer updates are disabled by {_INSTALL_POLICY}.")
    target = bundled_platform()
    if target is None:
        raise UpdateError(
            "Installer updates require a bundled Windows executable or native macOS app."
        )
    signer = _UPDATE_SIGNER_PINS[target]
    pin_pattern = r"[A-Z0-9]{10}" if target == "darwin" else r"[A-Fa-f0-9]{64}"
    if not signer or not re.fullmatch(pin_pattern, signer):
        raise UpdateError(
            "Installer updates are unavailable until the release signer is configured."
        )
    # Pad omitted components so versions such as 3.0 and 3.0.0 compare equally.
    available = (_parse_version(release.version) + (0, 0))[:3]
    running = (_parse_version(__version__) + (0, 0))[:3]
    if available <= running:
        raise UpdateError("The installer release must be newer than the running version.")
    name = (
        f"RemarkableSync-Setup-{release.version}.exe"
        if target == "win32"
        else "reMarkableSync-macOS.dmg"
    )
    installer = _asset(release, name)
    checksum = _asset(release, f"{name}.sha256")

    click.echo(f"Release: {__repository__}/releases/tag/{release.tag}")
    if release.notes:
        notes = "".join(
            character
            for character in release.notes[:4000]
            if character == "\n" or not unicodedata.category(character).startswith("C")
        )
        click.echo(notes)
    click.echo(f"Installer: {name}")
    click.echo("Quit any other running reMarkableSync instances before continuing.")
    if not click.confirm("Download, verify and open this installer?"):
        click.echo("Update cancelled.")
        return

    directory = None
    handed_off = False
    try:
        directory = Path(tempfile.mkdtemp(prefix="remarkablesync-update-"))
        path = directory / name
        digest = _download(path, installer, checksum)
        click.echo("SHA-256 verified. Checking platform signature...")
        if target == "win32":
            _handoff_windows(path, digest, signer, release.version)
        else:
            _handoff_macos(path, signer, release.version)
        handed_off = True
    except OSError as exc:
        raise UpdateError("Could not prepare or launch the installer.") from exc
    finally:
        if directory is not None and not handed_off:
            # If mount detection fails, preserve the directory and the original error.
            with suppress(OSError):
                if target != "darwin" or not (directory / "image").is_mount():
                    shutil.rmtree(directory, ignore_errors=True)
