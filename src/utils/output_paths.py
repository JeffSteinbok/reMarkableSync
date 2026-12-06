"""Stable notebook destinations for a particular output directory."""

import hashlib
import json
import logging
import os
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unicodedata import normalize

from . import sanitize_name


def notebook_output_stem(notebook: dict, *, pdf: bool) -> Path:
    """Return the legacy relative destination without the PDF extension."""
    hierarchy = notebook.get("folder_hierarchy") if pdf else None
    if hierarchy is not None:
        folders = [name for name, _ in hierarchy]
    else:
        folders = notebook.get("folder_path", "").split("/")
    name = sanitize_name(notebook["name"]) or f"notebook_{notebook['uuid'][:8]}"
    return Path(*(sanitize_name(folder) for folder in folders), name)


def _filesystem_aliases(root: Path) -> tuple[bool, bool]:
    """Check case and Unicode equivalence on the volume where exports will be written."""
    while not root.is_dir():
        root = root.parent
    try:
        with TemporaryDirectory(prefix=".rs-names-", dir=root) as probe:
            directory = Path(probe)
            (directory / "Case").touch()
            (directory / "é").touch()
            return (directory / "case").exists(), (directory / "e\u0301").exists()
    except OSError:
        # Existing files are still checked through their actual paths.
        return False, False


class NotebookOutputPaths:
    """Allocate paths against the full inventory, before selecting work for a run."""

    def __init__(
        self,
        backup_dir: Path,
        output_dir: Path,
        notebooks: list[dict],
        *,
        pdf: bool,
        live_uuids: set[str] | None = None,
    ) -> None:
        self._root = output_dir
        self._pdf = pdf
        self._kind = "PDF" if pdf else "Markdown"
        root_key = hashlib.sha256(os.fsencode(os.path.normcase(output_dir.resolve()))).hexdigest()
        self._state_path = backup_dir / "OutputPaths" / f"{self._kind.lower()}-{root_key}.json"
        try:
            saved = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            saved = {}
        self._previous = {
            uuid: Path(entry["folder"]) / entry["leaf"] for uuid, entry in saved.items()
        }
        self._assigned = {
            uuid: entry for uuid, entry in saved.items() if live_uuids is None or uuid in live_uuids
        }
        self._dirty = self._assigned != saved

        self._bases = {nb["uuid"]: notebook_output_stem(nb, pdf=pdf) for nb in notebooks}
        self._case_alias, self._unicode_alias = _filesystem_aliases(output_dir.absolute())
        self._paths: dict[str, Path] = {}
        self._claimed = {
            self._key(self._previous[uuid]) for uuid in self._assigned if uuid not in self._bases
        }
        self._folders = {
            self._path_key(parent) for base in self._bases.values() for parent in base.parents
        }
        self._reserved = {self._key(base) for base in self._bases.values()} | self._folders

        unassigned = []
        needs_reallocation = []
        stationary_bases = []
        for uuid, base in sorted(self._bases.items()):
            old = self._previous.get(uuid)
            if old is None:
                unassigned.append((uuid, base))
                stationary_bases.append(base)
            elif self._path_key(old.parent) != self._path_key(base.parent):
                previous_output = self._root / self._destination(old)
                if previous_output.exists() or previous_output.is_symlink():
                    self._claimed.add(self._key(old))
                needs_reallocation.append((uuid, base.with_name(old.name)))
            else:
                saved_stem = base.with_name(old.name)
                # A saved spelling can now alias another owner's destination.
                if self._key(saved_stem) in self._claimed:
                    needs_reallocation.append((uuid, saved_stem))
                else:
                    self._assign(uuid, saved_stem)
                stationary_bases.append(base)

        # A known notebook keeps its path when a new duplicate appears. With
        # several unknown notebooks the old shared output cannot be attributed.
        counts = Counter(self._key(base) for base in stationary_bases)
        for uuid, base in unassigned:
            key = self._key(base)
            destination = self._root / self._destination(base)
            wrong_kind = destination.exists() and destination.is_dir() == self._pdf
            if (
                counts[key] > 1
                or key in self._claimed
                or (self._pdf and key in self._folders)
                or destination.is_symlink()
                or wrong_kind
            ):
                base = self._suffixed(base, uuid)
            self._assign(uuid, base)

        # Keep established claims and avoid existing files when reallocating.
        for uuid, base in needs_reallocation:
            if self._unavailable(base, self._folders if self._pdf else set()):
                base = self._suffixed(self._bases[uuid], uuid)
            self._assign(uuid, base)

    def _path_key(self, path: Path) -> str:
        key = os.path.normpath(path.as_posix())
        if self._unicode_alias:
            key = normalize("NFC", key)
        return key.casefold() if self._case_alias else key

    def _destination(self, stem: Path) -> Path:
        return stem.with_name(f"{stem.name}.pdf") if self._pdf else stem

    def _key(self, stem: Path) -> str:
        return self._path_key(self._destination(stem))

    def _assign(self, uuid: str, base: Path) -> None:
        self._paths[uuid] = base
        self._claimed.add(self._key(base))

    def _suffixed(self, base: Path, uuid: str) -> Path:
        candidate = base.with_name(f"{base.name} ({uuid[:8]})")
        index = 1
        while self._unavailable(candidate, self._reserved):
            index += 1
            candidate = base.with_name(f"{base.name} ({uuid[:8]}-{index})")
        return candidate

    def _unavailable(self, stem: Path, reserved: set[str]) -> bool:
        destination = self._root / self._destination(stem)
        key = self._key(stem)
        # PDF conversion can also emit a diagnostic file beside the notebook.
        warning = self._root / stem.with_name(f"{stem.name}_unsupported.txt")
        return (
            key in reserved
            or key in self._claimed
            or destination.exists()
            or destination.is_symlink()
            or (self._pdf and (warning.exists() or warning.is_symlink()))
        )

    def __getitem__(self, uuid: str) -> Path:
        return self._paths[uuid]

    def save(self, uuids: Iterable[str]) -> None:
        paths = {uuid: self[uuid] for uuid in uuids}
        assignments = self._assigned | {
            uuid: {"folder": path.parent.as_posix(), "leaf": path.name}
            for uuid, path in paths.items()
        }
        if not self._dirty and assignments == self._assigned:
            return
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self._state_path.parent, delete=False
        ) as temporary:
            temp_path = Path(temporary.name)
            try:
                json.dump(assignments, temporary, indent=2, sort_keys=True)
                temporary.close()
                temp_path.replace(self._state_path)
            finally:
                temp_path.unlink(missing_ok=True)
        for uuid, path in paths.items():
            previous = self._previous.get(uuid, self._bases[uuid])
            if previous != path:
                logging.warning(
                    "%s output path changed for notebook %s from %s to %s",
                    self._kind,
                    uuid,
                    self._root / self._destination(previous),
                    self._root / self._destination(path),
                )
        self._assigned = assignments
        self._previous.update(paths)
        self._dirty = False
