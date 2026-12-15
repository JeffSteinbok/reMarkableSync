"""
RemarkableSync configuration management.

Handles loading, saving, and interactive editing of user configuration.
Config is stored as JSON in the platform-specific application data directory.
"""

import hashlib
import json
import logging
import os
import platform
import sys
from pathlib import Path
from typing import Any, Dict

from remarkablesync.__version__ import __version__

# Minimum config version required. Bump this when config format changes
# in a way that requires user to re-run the config wizard.
MIN_CONFIG_VERSION = "2.1.0"


def get_config_dir() -> Path:
    """Return the platform-appropriate config directory."""
    if platform.system() == "Windows":
        base = Path.home() / "AppData" / "Roaming"
    elif platform.system() == "Darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".config"
    return base / "remarkablesync"


def get_runtime_dir() -> Path:
    """Return machine-local storage for locks and other runtime state."""
    if platform.system() == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif platform.system() == "Darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "remarkablesync"


def get_lock_dir(backup_dir: Path) -> Path:
    """Keep per-backup locks local, even when the backup is cloud-synced."""
    identity = os.path.normcase(str(backup_dir.resolve()))
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return get_runtime_dir() / "locks" / key


def get_log_dir() -> Path:
    """Return the machine-local log directory."""
    if is_macos_app():
        return get_config_dir() / "logs"
    return get_runtime_dir() / "logs"


def get_config_path() -> Path:
    """Return the full path to the config file."""
    return get_config_dir() / "config.json"


def _default_backup_dir() -> str:
    """Return the default backup directory inside the app data folder."""
    return str(get_config_dir() / "backup")


def is_macos_app() -> bool:
    """Identify the executable inside the native macOS app bundle."""
    executable_dir = Path(sys.executable).parent
    return (
        sys.platform == "darwin"
        and getattr(sys, "frozen", False)
        and executable_dir.name == "MacOS"
        and executable_dir.parent.name == "Contents"
        and executable_dir.parent.parent.suffix == ".app"
    )


def _default_documents_dir() -> Path:
    """Return the user's Documents directory."""
    if platform.system() == "Windows":
        return Path.home() / "Documents"
    elif platform.system() == "Darwin":
        return Path.home() / "Documents"
    else:
        return Path.home() / "Documents"


# Default configuration values
# Note: password is stored in keyring only, not in config file
DEFAULT_CONFIG: Dict[str, Any] = {
    "connection_mode": "usb",
    "cloud_missing_policy": "keep",
    "wifi_host": "",
    "password_in_keyring": False,  # Flag only - actual password in system keyring
    "folders": [],
    "sync_actions": ["backup", "pdf", "ocr"],
    "ocr_output_dir": "",
    "output_dir": "",
    "embed_images": True,
    "inline_images": False,
    "attachment_folder": "",
    "pdf_dir": "",
    "ai_provider": "github",
    "ai_model": "",
    "ocr_custom_instructions": "",
    "pre_sync_command": "",
    "post_sync_command": "",
}


def get_custom_instructions_path() -> Path:
    """Return the default path for custom OCR instructions."""
    return get_config_dir() / "custom_instructions.md"


def load_custom_instructions() -> str:
    """Load custom OCR instructions from config path or default location.

    Returns:
        Custom instructions text, or empty string if not found.
    """
    config = load_config()
    custom_path = config.get("ocr_custom_instructions", "")

    # Use configured path or fall back to default
    if custom_path:
        path = Path(custom_path)
    else:
        path = get_custom_instructions_path()

    if path.exists():
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return ""


# All available sync actions
SYNC_ACTIONS = [
    ("backup", "Backup tablet files"),
    ("pdf", "PDF Conversion"),
    ("ocr", "AI Handwriting OCR & MD Export"),
]


def resolve_saved_directory(value: str | None) -> Path | None:
    """Preserve absent settings and expand home-relative saved directories."""
    return Path(value).expanduser() if value else None


def resolve_backup_dir(backup_dir: Path | None, config: Dict[str, Any]) -> Path:
    """Resolve the command-line backup directory or its saved default."""
    if backup_dir is not None:
        return backup_dir
    saved_dir = resolve_saved_directory(config.get("backup_dir"))
    if saved_dir is not None:
        return saved_dir
    if is_macos_app():
        return Path(_default_backup_dir())
    return Path("./remarkable_backup")


def load_config() -> Dict[str, Any]:
    """Load config from disk, returning defaults if file doesn't exist.

    On load, migrates any plaintext passwords to the system keyring and
    removes them from the config file for security.
    """
    path = get_config_path()
    if not path.exists():
        return dict(DEFAULT_CONFIG)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        if "output_dir" not in data and "vault_dir" in data:
            data["output_dir"] = data["vault_dir"]
        data.pop("vault_dir", None)
        data.pop("ocr_enabled", None)

        # Security migration: move plaintext password to keyring
        needs_save = _migrate_plaintext_password(data)

        # Merge with defaults so new keys are always present
        merged = dict(DEFAULT_CONFIG)
        merged.update(data)

        # Cascade-normalize sync_actions: if a later step is present,
        # all earlier steps must be too (e.g. "pdf" implies "backup").
        _action_order = [a for a, _ in SYNC_ACTIONS]
        actions = merged.get("sync_actions", [])
        valid = [a for a in actions if a in _action_order]
        if valid:
            highest = max(_action_order.index(a) for a in valid)
            merged["sync_actions"] = _action_order[: highest + 1]

        # Save config if we migrated a password
        if needs_save:
            save_config(merged)

        return merged
    except (json.JSONDecodeError, OSError):
        return dict(DEFAULT_CONFIG)


def _migrate_plaintext_password(data: Dict[str, Any]) -> bool:
    """Migrate plaintext password from config to keyring.

    A password already present in the keyring takes precedence over the
    legacy plaintext value. Remove the plaintext field in either case.

    Args:
        data: Config dictionary (modified in place)

    Returns:
        True if migration occurred and config needs saving, False otherwise.
    """
    plaintext_password = data.get("password", "")
    if not plaintext_password:
        # No plaintext password to migrate
        data.pop("password", None)  # Clean up empty field if present
        return False

    # Try to migrate to keyring
    try:
        from remarkablesync.backup.connection import ReMarkableConnection
        from remarkablesync.backup.credential_store import create_credential_store

        store = create_credential_store(use_keyring=True)
        service = ReMarkableConnection.KEYRING_SERVICE
        username = ReMarkableConnection.KEYRING_USERNAME
        if store.get_password(service, username):
            data["password_in_keyring"] = True
        elif store.set_password(service, username, plaintext_password):
            logging.info("Migrated SSH password from config file to system keyring")
            data["password_in_keyring"] = True
        else:
            logging.warning(
                "Could not migrate password to keyring - keyring unavailable. "
                "Password will be removed from config for security. "
                "You may need to re-enter it on next sync."
            )
            data["password_in_keyring"] = False
    except Exception as e:
        logging.warning("Password migration failed: %s", e)
        data["password_in_keyring"] = False

    # Always remove plaintext password from config
    del data["password"]
    return True


def save_config(config: Dict[str, Any]) -> Path:
    """Save config to disk with version stamp. Returns the path written.

    Security: Never saves plaintext passwords. If a 'password' key exists,
    it is stripped before saving.
    """
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    # Create a copy to avoid modifying the original
    config_to_save = dict(config)
    config_to_save.pop("ocr_enabled", None)

    # SECURITY: Never save plaintext passwords to disk
    if "password" in config_to_save:
        logging.warning("Stripping plaintext password from config before saving")
        del config_to_save["password"]

    # Stamp the config with current version
    config_to_save["config_version"] = __version__
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config_to_save, f, indent=2)
    return path


def _parse_version(version_str: str) -> tuple:
    """Parse version string into tuple for comparison."""
    try:
        parts = version_str.split(".")
        return tuple(int(p) for p in parts[:3])
    except (ValueError, AttributeError):
        return (0, 0, 0)


def check_config_version() -> tuple[bool, str]:
    """Check if the current config is compatible with this version.

    Returns:
        Tuple of (is_valid, message). If is_valid is False, user should
        re-run the config command.
    """
    if not get_config_path().exists():
        return False, "No configuration found. Please run: reMarkableSync config"

    config = load_config()
    config_version = config.get("config_version", "0.0.0")

    current = _parse_version(config_version)
    minimum = _parse_version(MIN_CONFIG_VERSION)

    if current < minimum:
        return False, (
            f"Your configuration (v{config_version}) is outdated.\n"
            f"This version requires config v{MIN_CONFIG_VERSION} or newer.\n"
            "Please run: reMarkableSync config"
        )
    return True, ""
