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


RELEASE = workflow("publish-release.yml")
JOBS = RELEASE["jobs"]
BUILD = JOBS["build-prerelease-zips"]
DRAFT = JOBS["create-zip-prerelease"]
ARCHIVES = ["reMarkableSync-Windows.zip", "reMarkableSync-macOS.zip"]


def test_only_explicit_zip_dispatch_can_skip_signing():
    # PyYAML parses the unquoted YAML key "on" as True.
    mode = workflow("release.yml")[True]["workflow_dispatch"]["inputs"]["zip_prerelease"]
    assert mode["type"] == "boolean" and mode["default"] is False
    stable = "needs.tag-release.outputs.kind == 'release'"
    for job in ("check-macos-credentials", "build-macos"):
        assert JOBS[job]["environment"] == "macos-release"
        assert "'release'" in JOBS[job]["if"]
        assert any("release/sign_macos.sh" in s.get("run", "") for s in JOBS[job]["steps"])
    for job in ("check-windows-credentials", "build-windows"):
        assert JOBS[job]["environment"] == "windows-release"
        assert "'release'" in JOBS[job]["if"]
        assert JOBS[job]["permissions"] == {"contents": "read"}
        assert JOBS[job]["steps"][0]["with"]["persist-credentials"] is False
    for job in ("build-windows", "build-macos"):
        assert JOBS[job]["if"] == stable
    assert " ".join(JOBS["create-release"]["if"].split()) == (
        f"{stable} && needs.build-windows.result == 'success' && needs.build-macos.result == 'success'"
    )

    tag = JOBS["tag-release"]
    assert tag["needs"] == [
        "classify",
        "test",
        "check-macos-credentials",
        "check-windows-credentials",
    ]
    assert " ".join(tag["if"].split()) == (
        "!cancelled() && !failure() && needs.classify.result == 'success' && "
        "needs.test.result == 'success' && needs.classify.outputs.version != '' && "
        "((needs.classify.outputs.kind == 'prerelease' && needs.check-macos-credentials.result == 'skipped' && "
        "needs.check-windows-credentials.result == 'skipped') || "
        "(needs.classify.outputs.kind == 'release' && needs.check-macos-credentials.result == 'success' && "
        "needs.check-windows-credentials.result == 'success'))"
    )
    assert any("refs/tags/$TAG" in s.get("run", "") for s in tag["steps"])
    stable_release = JOBS["create-release"]
    assert set(stable_release["needs"]) == {"tag-release", "build-windows", "build-macos"}
    assert stable_release["steps"][-1]["with"]["prerelease"] is False


def test_merged_release_and_prerelease_require_the_full_matrix_before_tagging():
    test = JOBS["test"]
    assert test["needs"] == "classify"
    assert test["if"] == (
        "needs.classify.outputs.kind == 'release' || needs.classify.outputs.kind == 'prerelease'"
    )
    assert test["uses"] == "./.github/workflows/common-test.yml"
    checkout = workflow("common-test.yml")["jobs"]["test"]["steps"][0]
    assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}
    assert test["with"] == {
        "os": "${{ matrix.os }}",
        "python-version": "${{ matrix.python-version }}",
    }
    assert test["strategy"]["matrix"] == {
        "os": ["ubuntu-latest", "macos-latest", "windows-latest"],
        "python-version": ["3.11", "3.12", "3.13"],
    }
    assert RELEASE["permissions"] == {"contents": "read"}
    assert "secrets" not in test and "continue-on-error" not in test
    assert RELEASE["concurrency"]["cancel-in-progress"] is False
    for platform in ("macos", "windows"):
        assert JOBS[f"check-{platform}-credentials"]["needs"] == ["classify", "test"]
        assert JOBS[f"build-{platform}"]["needs"] == "tag-release"


def test_only_two_profile_free_signer_invocations_receive_the_client_secret():
    preflight = JOBS["check-windows-credentials"]["steps"][-1]
    assert preflight["run"] == "./release/sign_windows.ps1 -CheckCredentials"
    assert (
        preflight["env"]["HAS_WINDOWS_CLIENT_SECRET"]
        == "${{ secrets.WINDOWS_CLIENT_SECRET != '' }}"
    )
    assert "AZURE_CLIENT_SECRET" not in preflight["env"]
    # Count expanded YAML aliases too, including references in job/workflow env or action inputs.
    assert str(RELEASE).count("secrets.WINDOWS_CLIENT_SECRET") == 3
    steps = JOBS["build-windows"]["steps"]
    for step in [preflight, *steps]:
        if "secrets.WINDOWS_" in str(step) or "GH_TOKEN" in step.get("env", {}):
            assert step["shell"] == "pwsh -NoLogo -NoProfile -NonInteractive -File {0}"
    signers = [s for s in steps if "AZURE_CLIENT_SECRET" in s.get("env", {})]
    assert [s["env"]["SIGN_TARGET"] for s in signers] == [
        r"dist\reMarkableSync\RemarkableSync.exe",
        "RemarkableSync-Setup-${{ needs.tag-release.outputs.new_version }}.exe",
    ]
    for step in signers:
        assert step["working-directory"] == "${{ runner.temp }}"
        assert step["env"]["AZURE_CLIENT_SECRET"] == "${{ secrets.WINDOWS_CLIENT_SECRET }}"
        assert step["env"]["AZURE_TOKEN_CREDENTIALS"] == "EnvironmentCredential"
        # Allow only the inline signer and its guards, never setup, checkout scripts or verification.
        assert step["run"].splitlines() == [
            "$ErrorActionPreference = 'Stop'",
            "if ([string]::IsNullOrWhiteSpace($env:AZURE_CLIENT_SECRET)) { throw 'Missing client secret' }",
            r'& "$env:RUNNER_TEMP\signing\AzureSignTool.exe" sign -q -kvm `',
            '    -kvu "https://$env:WINDOWS_VAULT_NAME.vault.azure.net" -kvc $env:WINDOWS_CERTIFICATE_NAME `',
            r'    -fd sha256 -tr http://timestamp.digicert.com -td sha256 "$env:GITHUB_WORKSPACE\$env:SIGN_TARGET"',
            "exit $LASTEXITCODE",
        ]


def test_windows_signing_and_verification_precede_packaging_and_upload():
    steps = JOBS["build-windows"]["steps"]
    sign_exe, sign_setup = [s for s in steps if "AZURE_CLIENT_SECRET" in s.get("env", {})]
    for step in (sign_exe, sign_setup):
        verify = steps[steps.index(step) + 1]
        assert verify["env"] == {"WINDOWS_SIGNER_SHA256": "${{ secrets.WINDOWS_SIGNER_SHA256 }}"}
        assert (
            verify["run"]
            == "./release/sign_windows.ps1 -VerifyOnly -Path " + step["env"]["SIGN_TARGET"]
        )
    [setup] = [s for s in steps if "dotnet tool install" in s.get("run", "")]
    assert setup["working-directory"] == "${{ runner.temp }}"
    assert "AzureSignTool --version 8.0.0" in setup["run"]
    assert steps.index(setup) < steps.index(sign_exe)
    [build] = [s for s in steps if "pyinstaller --clean" in s.get("run", "")]
    [installer] = [s for s in steps if "normalize_product_version.py" in s.get("run", "")]
    [package] = [s for s in steps if s.get("uses") == "./.github/actions/build-windows-zip"]
    assert package["with"]["prebuilt"] == "true"
    composite = workflow("../actions/build-windows-zip/action.yml")
    assert composite["inputs"]["prebuilt"]["default"] == "false"
    assert composite["runs"]["steps"][0]["if"] == "inputs.prebuilt != 'true'"
    assert steps.index(build) < steps.index(sign_exe) < steps.index(installer)
    assert steps.index(installer) < steps.index(sign_setup) < steps.index(package)
    verify, upload = steps[-2:]
    assert verify["run"].count("sign_windows.ps1 -VerifyOnly") == 2
    assert verify["run"].rindex("-VerifyOnly") < verify["run"].index("Get-FileHash")
    assert upload["with"]["name"] == "windows-release-assets"
    assert not any(step.get("continue-on-error") for step in steps)
    for job in (BUILD, workflow("build-executables.yml")["jobs"]["build-windows"]):
        assert "prebuilt" not in str(job)
        assert "windows-release" not in str(job)
        assert "secrets.WINDOWS_" not in str(job)


@pytest.mark.skipif(not shutil.which("pwsh"), reason="Needs PowerShell 7")
def test_windows_signing_guards_without_credentials_or_network():
    # Stub the SDK and the signature result. Never invoke the signing operation.
    checks = r"""
    $ErrorActionPreference = 'Stop'
    $scriptPath = './release/sign_windows.ps1'
    function Assert-Rejected($Operation, $Expected) {
        try { & $Operation }
        catch {
            if ($_.Exception.Message -notlike "*$Expected*") { throw }
            return
        }
        throw "Expected rejection: $Expected"
    }

    $env:WINDOWS_SIGNER_SHA256 = 'A' * 64
    $env:WINDOWS_VAULT_NAME = 'vault'
    $env:WINDOWS_CERTIFICATE_NAME = 'certificate'
    $env:AZURE_TENANT_ID = 'tenant'
    $env:AZURE_CLIENT_ID = 'client'
    $env:HAS_WINDOWS_CLIENT_SECRET = 'false'
    Assert-Rejected { & $scriptPath -CheckCredentials } 'WINDOWS_CLIENT_SECRET'
    $env:HAS_WINDOWS_CLIENT_SECRET = 'true'
    & $scriptPath -CheckCredentials

    function Get-ChildItem { @{ FullName = 'Test-SignTool' } }
    function Test-SignTool {
        if (($args -join ' ') -ne 'verify /pa /all /tw file.exe') { throw 'Wrong SDK options' }
        $global:LASTEXITCODE = $toolStatus
    }
    function Get-AuthenticodeSignature { $signature }
    $cert = [pscustomobject]@{}
    $cert | Add-Member ScriptMethod GetCertHashString { 'A' * 64 }
    $signature = [pscustomobject]@{
        Status = 'Valid'
        SignatureType = 'Authenticode'
        SignerCertificate = $cert
        TimeStamperCertificate = $true
    }
    $verify = { & $scriptPath -VerifyOnly -Path file.exe }
    $toolStatus = 0
    & $verify
    $toolStatus = 2
    Assert-Rejected $verify 'SignTool verification failed'
    $toolStatus = 0
    $signature.TimeStamperCertificate = $null
    Assert-Rejected $verify 'timestamped Authenticode'
    $signature.TimeStamperCertificate = $true
    $signature.Status = 'HashMismatch'
    Assert-Rejected $verify 'timestamped Authenticode'
    $signature.Status = 'Valid'
    $env:WINDOWS_SIGNER_SHA256 = 'B' * 64
    Assert-Rejected $verify 'Unexpected Windows signing certificate'
    """
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", checks],
        cwd=WORKFLOWS.parents[1],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_portable_jobs_require_both_tested_zips_without_signing():
    for job in (BUILD, DRAFT):
        assert "environment" not in job
        assert "secrets." not in str(job)
        assert (
            "!cancelled() && needs.tag-release.outputs.kind == 'prerelease' && needs.tag-release.result == 'success'"
            in job["if"]
        )
    assert "needs.build-prerelease-zips.result == 'success'" in DRAFT["if"]
    assert BUILD["permissions"] == {"contents": "read"}
    assert BUILD["strategy"]["matrix"]["include"] == [
        {"os": "windows-latest", "platform": "Windows"},
        {"os": "macos-latest", "platform": "macOS"},
    ]
    steps = BUILD["steps"]
    assert steps[0]["with"]["ref"] == "refs/tags/v${{ needs.tag-release.outputs.new_version }}"
    assert steps[1]["env"]["RELEASE_COMMIT"] == "${{ needs.tag-release.outputs.release_commit }}"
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
