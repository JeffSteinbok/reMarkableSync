"""
Auto-update checker for RemarkableSync.

Checks the GitHub Releases API for newer versions, caching the result
so the check runs at most once per day.
"""

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any, Optional, Tuple

from remarkablesync.__version__ import __repository__, __version__
from remarkablesync.config import get_config_dir

# GitHub API endpoint for the latest release
_REPO_API = "https://api.github.com/repos/JeffSteinbok/RemarkableSync/releases/latest"

# Minimum seconds between automatic update checks (24 hours)
_CHECK_INTERVAL = 86400


class UpdateError(Exception):
    """An update could not be checked, verified, or handed to the installer."""


@dataclass(frozen=True)
class Release:
    tag: str
    version: str
    notes: str
    assets: tuple[dict[str, Any], ...]


def _cache_path() -> Path:
    """Return the path to the update-check cache file."""
    return get_config_dir() / "update_check.json"


def _parse_version(version_str: str) -> Tuple[int, ...]:
    """Parse a version string like '2.0.4' or 'v2.0.4' into a tuple of ints."""
    v = version_str.lstrip("v")
    try:
        return tuple(int(p) for p in v.split("."))
    except (ValueError, AttributeError):
        return (0,)


def _read_cache() -> dict:
    """Read the cached update-check result."""
    path = _cache_path()
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _write_cache(data: dict) -> None:
    """Write update-check result to the cache file."""
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass


def fetch_latest_release() -> Release:
    """Query GitHub's latest stable release and report network or metadata errors."""
    req = urllib.request.Request(
        _REPO_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"RemarkableSync/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            data = json.load(response)
    except (OSError, HTTPException) as exc:
        raise UpdateError(
            "Could not check GitHub Releases. Check your connection, HTTPS proxy "
            "or organization’s GitHub access and try again."
        ) from exc
    except ValueError as exc:
        raise UpdateError("GitHub returned unreadable release data.") from exc

    tag = data.get("tag_name") if isinstance(data, dict) else None
    if not isinstance(tag, str) or not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){0,2}", tag):
        raise UpdateError("GitHub returned an invalid release version.")
    notes = data.get("body")
    assets = data.get("assets")
    return Release(
        tag,
        tag.removeprefix("v"),
        notes if isinstance(notes, str) else "",
        (
            tuple(asset for asset in assets if isinstance(asset, dict))
            if isinstance(assets, list)
            else ()
        ),
    )


def check_latest_release() -> Release | None:
    """Check GitHub now, reporting failures and refreshing the notification cache."""
    release = fetch_latest_release()
    _write_cache({"last_check": time.time(), "latest_version": release.version})
    return release if _parse_version(release.version) > _parse_version(__version__) else None


def _fetch_latest_version() -> Optional[str]:
    """Fetch the release version for the quiet startup notification."""
    try:
        return fetch_latest_release().version
    except UpdateError:
        return None


def check_for_update(force: bool = False) -> Optional[str]:
    """Check whether a newer version is available.

    Args:
        force: If True, ignore the cache and always query GitHub.

    Returns:
        The latest version string if an update is available, or None if
        the current version is up-to-date (or the check was skipped/failed).
    """
    cache = _read_cache()
    now = time.time()

    # Return cached result if still fresh (unless forced)
    if not force:
        last_check = cache.get("last_check", 0)
        if now - last_check < _CHECK_INTERVAL:
            cached_latest = cache.get("latest_version")
            if isinstance(cached_latest, str) and _parse_version(cached_latest) > _parse_version(
                __version__
            ):
                return cached_latest
            return None

    latest = _fetch_latest_version()
    if latest is None:
        return None

    # Update cache
    _write_cache({"last_check": now, "latest_version": latest})

    if _parse_version(latest) > _parse_version(__version__):
        return latest

    return None


def format_update_message(latest_version: str) -> str:
    """Return a formatted update notification string."""
    from remarkablesync.update_installer import bundled_platform, installation_enabled

    if bundled_platform():
        instructions = (
            "  Run check-update --install to review and install the update.\n"
            if installation_enabled()
            else ""
        )
    else:
        instructions = "  pip install --upgrade remarkablesync\n  brew upgrade remarkablesync\n"
    return (
        f"⬆ Update available: v{latest_version} (you have v{__version__})\n"
        f"{instructions}"
        f"  Or download from: {__repository__}/releases/latest\n"
    )
