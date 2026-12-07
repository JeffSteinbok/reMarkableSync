"""
Backup Manager - Internal Helper Module

This is a helper module providing backup orchestration functionality.
Do not run directly - use RemarkableSync.py as the entry point.

Entry Point:
    RemarkableSync.py backup [OPTIONS]
    RemarkableSync.py sync [OPTIONS]

This module provides:
- SSH connection management to reMarkable tablet
- File synchronization with incremental updates
- Metadata management and tracking
- Optional automatic PDF conversion after backup
"""

import json
import logging
import os
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import paramiko
from scp import SCPException

from ..utils import BackupManifest, write_manifest
from ..utils.notebook_metadata import is_trashed
from .cloud_connection import ReMarkableCloudConnection
from .connection import ReMarkableConnection
from .metadata import FileMetadata
from .protocols import DEFAULT_TABLET_CONFIG, ConnectionProtocol, TabletConfig

CHECKPOINT_INTERVAL = 100


class ReMarkableBackup:  # pylint: disable=too-many-instance-attributes
    """Main backup orchestrator for reMarkable tablet.

    Coordinates SSH connection, file synchronization, metadata management,
    and optional PDF conversion to provide a complete backup solution.

    Key features:
    - Incremental sync based on file modification times
    - Integrity verification using MD5 checksums
    - Automatic PDF conversion integration
    - Progress tracking and detailed logging
    """

    def __init__(
        self,
        backup_dir: Path,
        password: Optional[str] = None,
        host: str = "10.11.99.1",
        use_wifi: bool = False,
        use_cloud: bool = False,
        wifi_host: str = "",
        pre_sync_command: str = "",
        post_sync_command: str = "",
        connection: Optional[ConnectionProtocol] = None,
        tablet_config: Optional[TabletConfig] = None,
        config: Optional[Dict[str, Any]] = None,
    ):
        """Initialize backup orchestrator.

        Args:
            backup_dir: Local directory to store backup files
            password: SSH password for tablet (prompted if not provided)
            host: Tablet IP/hostname (USB default: 10.11.99.1)
            use_wifi: Connect via Wi-Fi instead of USB
            use_cloud: Download from reMarkable Cloud instead of the tablet
            wifi_host: Wi-Fi IP/hostname (auto-discovered if empty)
            pre_sync_command: Shell command to run before SSH connects.
            post_sync_command: Shell command to run after SSH disconnects.
            connection: Optional connection instance for dependency injection.
            tablet_config: Tablet-specific configuration (paths, etc.).
            config: Application configuration dict (injected instead of loading globally).
        """
        self.backup_dir = backup_dir
        self.files_dir = backup_dir / "Notebooks"
        self.templates_dir = backup_dir / "Templates"
        self.metadata_file = backup_dir / "sync_metadata.json"

        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.templates_dir.mkdir(parents=True, exist_ok=True)

        # Store injected config or None (will load on demand if needed)
        self._config = config

        # Use injected connection or create default
        if connection is not None:
            self.connection = connection
        elif use_cloud:
            self.connection = ReMarkableCloudConnection(
                tablet_config=tablet_config,
                missing_policy=self._get_config().get("cloud_missing_policy", "keep"),
            )
        else:
            self.connection = ReMarkableConnection(
                password=password,
                host=host,
                use_wifi=use_wifi,
                wifi_host=wifi_host,
                pre_sync_command=pre_sync_command,
                post_sync_command=post_sync_command,
            )
        self.metadata = FileMetadata(self.metadata_file)
        self._pending_paths: set[str] = set()

        # Use injected tablet config or default
        self._tablet_config = tablet_config or DEFAULT_TABLET_CONFIG

        # ReMarkable paths (from tablet config)
        self.remote_xochitl_dir = self._tablet_config.xochitl_dir
        self.remote_templates_dir = self._tablet_config.templates_dir

    def _get_config(self) -> Dict[str, Any]:
        """Get configuration, loading from disk if not injected."""
        if self._config is not None:
            return self._config
        from ..config import load_config

        return load_config()

    def _resolve_allowed_uuids(
        self, *, trash_metadata: Optional[Dict[str, dict]] = None
    ) -> Optional[Set[str]]:
        """Resolve which notebook UUIDs belong to the configured folder filter.

        Reads .metadata files from the tablet over SSH (already connected)
        to determine folder hierarchy, then returns UUIDs that belong to
        selected folders. Returns None if no filter is configured.
        Populates trash_metadata by relative filename when supplied so local
        metadata can be refreshed.
        """
        config = self._get_config()
        folder_names = config.get("folders", [])
        if not folder_names:
            print("  Syncing: all folders")
            return None

        print(f"  Syncing folders: {', '.join(folder_names)}")

        # Read all metadata files from the tablet in one command
        stdout, stderr, exit_code = self.connection.execute_command(
            f"for f in {self.remote_xochitl_dir}/*.metadata; do "
            f'[ -f "$f" ] && echo "FILE:$(basename $f .metadata)" && cat "$f"; '
            f"done"
        )
        if exit_code != 0:
            logging.warning("Could not read metadata for folder filtering")
            return None

        # Parse all metadata
        metadata_cache: Dict[str, dict] = {}
        current_uuid = None
        current_lines = []
        for line in stdout.split("\n"):
            if line.startswith("FILE:"):
                if current_uuid and current_lines:
                    try:
                        metadata_cache[current_uuid] = json.loads("\n".join(current_lines))
                    except (json.JSONDecodeError, ValueError):
                        pass
                current_uuid = line[5:].strip()
                current_lines = []
            else:
                current_lines.append(line)
        if current_uuid and current_lines:
            try:
                metadata_cache[current_uuid] = json.loads("\n".join(current_lines))
            except (json.JSONDecodeError, ValueError):
                pass

        # Walk parent chain to find top-level folder for each UUID
        metadata_cache = {
            uuid: meta for uuid, meta in metadata_cache.items() if isinstance(meta, dict)
        }
        include_root = "(Root)" in folder_names
        real_folder_names = [f for f in folder_names if f != "(Root)"]

        def _get_top_folder(uuid: str) -> str:
            visited = set()
            current = uuid
            while current and current not in visited:
                visited.add(current)
                meta = metadata_cache.get(current)
                if not meta:
                    return ""
                parent = meta.get("parent", "")
                if not parent:
                    if meta.get("type") == "CollectionType":
                        return meta.get("visibleName", "")
                    return ""
                parent_meta = metadata_cache.get(parent)
                if parent_meta and not parent_meta.get("parent", ""):
                    return parent_meta.get("visibleName", "")
                current = parent
            return ""

        allowed = set()
        for uuid, meta in metadata_cache.items():
            if is_trashed(uuid, metadata_cache):
                if trash_metadata is not None:
                    trash_metadata[f"{uuid}.metadata"] = meta
                continue
            parent = meta.get("parent", "")
            # Root-level items (no parent)
            if include_root and not parent:
                allowed.add(uuid)
                continue
            # Items inside selected folders
            top = _get_top_folder(uuid)
            if top and top in real_folder_names:
                allowed.add(uuid)

        logging.info(
            "Folder filter: %d/%d items in selected folders",
            len(allowed),
            len(metadata_cache),
        )
        print(f"  Found {len(allowed)} notebooks in selected folders")
        return allowed

    def _do_backup_files(
        self,
        on_updated: Optional[Callable[[Set[str], Dict[str, Optional[Set[str]]]], None]] = None,
        *,
        force: bool,
        verify: bool = False,
    ) -> Tuple[bool, Set[str], Dict[str, Set[str]]]:  # pylint: disable=too-many-branches
        """Backup files from reMarkable tablet. Assumes connection is already open."""
        logging.info("Starting file backup...")

        self._pending_paths.clear()
        updated_notebooks: set[str] = set()
        updated_pages: dict[str, set[str]] = {}
        pending_pages: dict[str, set[str] | None] = {}

        def track_update(remote_path: str) -> None:
            self._pending_paths.add(remote_path)
            relative_path = os.path.relpath(remote_path, self.remote_xochitl_dir)
            first, *rest = Path(relative_path).parts
            notebook_uuid = first if rest else first.split(".", 1)[0]
            if len(notebook_uuid) != 36:
                return
            updated_notebooks.add(notebook_uuid)
            suffix = Path(relative_path).suffix
            if rest and suffix == ".rm":
                page_id = Path(rest[-1]).stem
                updated_pages.setdefault(notebook_uuid, set()).add(page_id)
                pages = pending_pages.setdefault(notebook_uuid, set())
                if pages is not None:
                    pages.add(page_id)
            elif suffix == ".pdf":
                pending_pages[notebook_uuid] = None
            else:
                pending_pages.setdefault(notebook_uuid, set())

        def checkpoint() -> None:
            # Queue downstream work before the metadata marks these files as up to date.
            if on_updated is not None and pending_pages:
                on_updated(set(pending_pages), pending_pages.copy())
                pending_pages.clear()
            if self.metadata.dirty:
                self.metadata.save()

        try:
            trash_metadata: Dict[str, dict] = {}
            allowed_uuids = self._resolve_allowed_uuids(trash_metadata=trash_metadata)

            # Get list of remote files
            from src.utils.console import console

            with console.status("[bold blue]Scanning tablet files..."):
                remote_files = self.connection.list_files(self.remote_xochitl_dir)
            print(f"  Scanned {len(remote_files)} files on tablet")

            if not remote_files:
                logging.warning("No files found on reMarkable tablet")
                return True, set(), {}

            all_remote_files = list(remote_files)

            # Apply folder filter — only sync files belonging to allowed UUIDs
            if allowed_uuids is not None:

                def _file_in_allowed(rf):
                    rel = os.path.relpath(rf["path"], self.remote_xochitl_dir)
                    parts = rel.split(os.sep)
                    # Extract UUID from path (e.g. "uuid.metadata" or "uuid/page.rm")
                    first = parts[0].split(".")[0]
                    if len(first) == 36:
                        # Refresh trash metadata so cached notebooks stop appearing in exports.
                        if rel in trash_metadata:
                            return True
                        return first in allowed_uuids
                    return True  # Non-UUID files (e.g. version) always synced

                before = len(remote_files)
                remote_files = [rf for rf in remote_files if _file_in_allowed(rf)]
                print(f"  Filtered to {len(remote_files)} files (from {before} total)")

            if not remote_files:
                logging.warning("No files found on reMarkable tablet")
                return True, set(), {}

            # Filter files that need syncing
            files_to_sync = []
            for remote_file in remote_files:
                relative_path = os.path.relpath(remote_file["path"], self.remote_xochitl_dir)
                local_path = self.files_dir / relative_path

                if self.metadata.data.get(remote_file["path"], {}).get("pending"):
                    track_update(remote_file["path"])

                needs_sync = force or self.metadata.should_sync_file(
                    remote_file, local_path, verify=verify
                )
                if not needs_sync and relative_path in trash_metadata:
                    # Matching size and mtime do not prove that cached ancestry is current.
                    needs_sync = self._trash_metadata_changed(
                        local_path, trash_metadata[relative_path]
                    )
                if needs_sync:
                    files_to_sync.append((remote_file, local_path))

            self.connection.reconcile_missing_files(
                self.files_dir,
                self.remote_xochitl_dir,
                all_remote_files,
            )

            if not files_to_sync:
                print("  All files are up to date")
                logging.info("All files are up to date")
                return True, updated_notebooks, updated_pages

            file_description = "files" if force else "changed files"
            print(f"  Downloading {len(files_to_sync)} {file_description}...")

            from src.utils.console import create_progress, print_error

            batch = (
                self.connection.download_batch(remote["path"] for remote, _ in files_to_sync)
                if isinstance(self.connection, ReMarkableCloudConnection)
                else nullcontext()
            )
            with batch, create_progress("Downloading") as progress:
                total_files = len(files_to_sync)
                task = progress.add_task("Downloading", total=total_files)
                downloaded = 0
                for file_number, (remote_file, local_path) in enumerate(files_to_sync, start=1):
                    remote_path = remote_file["path"]
                    try:
                        local_path.parent.mkdir(parents=True, exist_ok=True)
                        self.connection.get(remote_path, str(local_path))
                        self.metadata.update_file_metadata(remote_file, local_path, pending=True)
                        track_update(remote_path)
                    except (OSError, SCPException) as e:
                        print_error(f"  ERR - Failed to download {remote_path}: {e}")
                    else:
                        downloaded += 1
                        if downloaded % CHECKPOINT_INTERVAL == 0:
                            checkpoint()
                        logging.info(
                            "Backup: %s (file %d/%d)",
                            local_path.name,
                            file_number,
                            total_files,
                        )
                    progress.update(task, advance=1, description=local_path.name[:40])

            if updated_notebooks:
                logging.debug("Updated notebook UUIDs: %s", sorted(updated_notebooks))

            logging.info(
                "File backup completed successfully. Updated %d notebooks.", len(updated_notebooks)
            )
            return True, updated_notebooks, updated_pages

        except (paramiko.SSHException, OSError) as e:
            logging.error("Backup failed: %s", e)
            return False, set(), {}
        finally:
            checkpoint()

    @staticmethod
    def _trash_metadata_changed(local_path: Path, remote_metadata: dict) -> bool:
        """Check the fields used to resolve trash status from the local backup."""
        try:
            local_metadata = json.loads(local_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        return (
            not isinstance(local_metadata, dict)
            or local_metadata.get("parent", "") != remote_metadata.get("parent", "")
            or (local_metadata.get("deleted") is True) != (remote_metadata.get("deleted") is True)
        )

    def _do_backup_templates(self, *, force: bool, verify: bool = False) -> bool:
        """Backup template files from reMarkable tablet. Assumes connection is already open."""
        logging.info("Starting template backup...")

        try:
            # Get list of template files
            remote_files = self.connection.list_files(self.remote_templates_dir)

            if not remote_files:
                logging.warning("No template files found on reMarkable tablet")
                return True

            # Filter templates that need syncing
            files_to_sync = []
            for remote_file in remote_files:
                relative_path = os.path.relpath(remote_file["path"], self.remote_templates_dir)
                local_path = self.templates_dir / relative_path

                if force or self.metadata.should_sync_file(remote_file, local_path, verify=verify):
                    files_to_sync.append((remote_file, local_path))

            if not files_to_sync:
                logging.info("All template files are up to date")
                return True

            logging.info("Syncing %d template files...", len(files_to_sync))

            # Download template files with progress bar
            from src.utils.console import create_progress, print_error

            with create_progress("Templates") as progress:
                task = progress.add_task("Templates", total=len(files_to_sync))
                downloaded = 0
                for remote_file, local_path in files_to_sync:
                    try:
                        local_path.parent.mkdir(parents=True, exist_ok=True)

                        self.connection.get(remote_file["path"], str(local_path))

                        self.metadata.update_file_metadata(remote_file, local_path)

                    except (OSError, SCPException) as e:
                        print_error(f"  ERR - Failed to download {remote_file['path']}: {e}")
                    else:
                        downloaded += 1
                        if downloaded % CHECKPOINT_INTERVAL == 0:
                            self.metadata.save()

                    progress.update(task, advance=1, description=local_path.name[:40])

            logging.info("Template backup completed successfully")
            return True

        except (paramiko.SSHException, OSError) as e:
            logging.error("Template backup failed: %s", e)
            return False
        finally:
            if self.metadata.dirty:
                self.metadata.save()

    def find_notebooks(self) -> List[Dict]:
        """Find and parse notebook metadata.

        Scans the backup directory for .metadata files and extracts
        notebook information including name, type, and associated files.

        Returns:
            List of dictionaries containing notebook information
        """
        notebooks = []

        # Look for .metadata files which indicate notebooks/documents
        for metadata_file in self.files_dir.glob("*.metadata"):
            try:
                with open(metadata_file, "r", encoding="utf-8") as f:
                    metadata = json.load(f)

                uuid = metadata_file.stem
                notebook_info = {
                    "uuid": uuid,
                    "name": metadata.get("visibleName", "Untitled"),
                    "type": metadata.get("type", "unknown"),
                    "parent": metadata.get("parent", ""),
                    "metadata_file": metadata_file,
                    "content_file": self.files_dir / f"{uuid}.content",
                    "rm_files": list(self.files_dir.glob(f"{uuid}/*.rm")),
                    "pagedata_files": list(self.files_dir.glob(f"{uuid}/*.json")),
                }

                if notebook_info["content_file"].exists():
                    notebooks.append(notebook_info)

            except (OSError, json.JSONDecodeError) as e:
                logging.warning("Failed to parse %s: %s", metadata_file, e)

        return notebooks

    def convert_to_pdf(self, notebook: Dict) -> Optional[Path]:
        """Convert notebook to PDF using available tools.

        Creates a placeholder metadata file for the notebook.
        In a full implementation, this would integrate with PDF conversion tools.

        Args:
            notebook: Dictionary containing notebook information

        Returns:
            Optional[Path]: Path to created file, None on error
        """
        output_path = self.backup_dir / "PDF" / f"{notebook['name']}.pdf"

        # For now, create a placeholder PDF indicating conversion is needed
        # In a real implementation, you would integrate with rm2pdf or rmc
        try:
            with open(output_path.with_suffix(".txt"), "w", encoding="utf-8") as f:
                f.write(f"Notebook: {notebook['name']}\n")
                f.write(f"UUID: {notebook['uuid']}\n")
                f.write(f"Type: {notebook['type']}\n")
                f.write(f"RM Files: {len(notebook['rm_files'])}\n")
                f.write(f"Pages: {len(notebook['pagedata_files'])}\n")
                f.write("\nTo convert to PDF, you'll need to install rmc or rm2pdf tools\n")
                f.write("See: https://github.com/ricklupton/rmc\n")

            logging.info("Created metadata for %s", notebook["name"])
            return output_path.with_suffix(".txt")

        except OSError as e:
            logging.error("Failed to create PDF metadata for %s: %s", notebook["name"], e)
            return None

    def run_backup(
        self,
        force_convert_all: bool = False,
        convert_to_pdf: bool = False,
        backup_templates: bool = True,
        on_updated: Optional[Callable[[Set[str], Dict[str, Optional[Set[str]]]], None]] = None,
        *,
        force: bool = False,
        verify: bool = False,
    ) -> Tuple[bool, Set[str], Dict[str, Set[str]]]:
        """Run complete backup process with optional PDF conversion.

        Args:
            force_convert_all: If True, convert all notebooks to PDF regardless of sync status
            convert_to_pdf: If True, automatically convert notebooks to PDF using hybrid converter
            backup_templates: If True, backup template files from the tablet (default: True)
            on_updated: Record downloaded notebook changes before saving sync metadata.
            force: Download all selected files, even if they are already up to date.
            verify: Hash local files even when their size and mtime match.

        Returns:
            Tuple of (success, updated_notebook_uuids, updated_pages)
        """
        logging.info("Starting reMarkable backup process")

        if not self.connection.connect():
            return False, set(), {}

        updated_notebook_uuids: Set[str] = set()
        updated_pages: Dict[str, Set[str]] = {}

        # Both stages require the resolved download policy so forwarding it cannot be skipped.
        try:
            success, updated_notebook_uuids, updated_pages = self._do_backup_files(
                on_updated, force=force, verify=verify
            )
            if not success:
                return False, set(), {}

            if backup_templates:
                templates_success = self._do_backup_templates(force=force, verify=verify)
                if not templates_success:
                    logging.warning("Template backup failed, but continuing with main backup")
        finally:
            self.connection.disconnect()

        write_manifest(
            self.backup_dir, BackupManifest.UPDATED_NOTEBOOKS, sorted(updated_notebook_uuids)
        )

        if convert_to_pdf:
            ok = self.run_pdf_conversion(updated_notebook_uuids, force_convert_all, updated_pages)
            if not ok:
                return False, updated_notebook_uuids, updated_pages

        # Keep checkpointed changes discoverable after an interrupted run or PDF conversion.
        for path in self._pending_paths:
            entry = self.metadata.data.get(path, {})
            if entry.pop("pending", False):
                self.metadata.dirty = True
        if self.metadata.dirty:
            self.metadata.save()

        logging.info("Backup process completed successfully")
        return True, updated_notebook_uuids, updated_pages

    def run_pdf_conversion(
        self,
        updated_notebook_uuids: Set[str],
        force_convert_all: bool = False,
        updated_pages: Optional[Dict[str, Set[str]]] = None,
    ) -> bool:
        """Run PDF conversion using the converter module.

        Args:
            updated_notebook_uuids: Set of notebook UUIDs that were updated during sync
            force_convert_all: If True, convert all notebooks regardless of sync status
            updated_pages: Dict mapping notebook UUID to set of changed page IDs

        Returns:
            bool: True if conversion successful, False otherwise
        """
        from ..config import resolve_saved_directory
        from ..rm_pdf_converter import run_conversion

        logging.info("Starting PDF conversion...")

        # Get config (injected or loaded)
        config = self._get_config()

        output_dir = resolve_saved_directory(config.get("pdf_dir"))
        if output_dir is None:
            output_dir = self.backup_dir / "PDF"
            logging.warning("No pdf_dir configured, falling back to %s", output_dir)

        if not updated_notebook_uuids and not force_convert_all:
            logging.info("No notebooks were updated - skipping PDF conversion")
            return True

        folder_filter = config.get("folders", []) or None

        try:
            success, _converted, _merged = run_conversion(
                backup_dir=self.backup_dir,
                output_dir=output_dir,
                verbose="INF",
                sample=None,
                notebook_filter=None,
                updated_uuids=updated_notebook_uuids if not force_convert_all else None,
                updated_pages=updated_pages,
                folder_filter=folder_filter,
            )

            if success:
                logging.info("PDF conversion completed successfully")
            else:
                logging.error("PDF conversion failed")

            return success

        except Exception as e:  # pylint: disable=broad-except
            logging.error("Failed to execute PDF conversion: %s", e)
            return False
