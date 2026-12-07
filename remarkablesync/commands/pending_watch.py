"""Durable work queued by the incremental Markdown watch pipeline."""

import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def _is_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value not in {".", ".."}
        and not any(char in value for char in "/\\:\0")
    )


def _is_page_list(value: object) -> bool:
    return (
        isinstance(value, list)
        and all(_is_id(page) for page in value)
        and len(value) == len(set(value))
    )


def _valid_state(state: object) -> bool:
    if not isinstance(state, dict):
        return False
    pdf = state.get("pdf", {})
    markdown = state.get("markdown", {})
    rendered = state.get("rendered", {})
    merge_baselines = state.get("merge_baselines", {})
    return (
        isinstance(pdf, dict)
        and all(
            _is_id(uuid) and (pages is None or _is_page_list(pages)) for uuid, pages in pdf.items()
        )
        and isinstance(markdown, dict)
        and all(
            _is_id(uuid)
            and isinstance(entry, dict)
            and _is_page_list(entry.get("order"))
            and _is_page_list(entry.get("pages"))
            and bool(entry["pages"])
            and set(entry["pages"]).issubset(entry["order"])
            for uuid, entry in markdown.items()
        )
        and isinstance(rendered, dict)
        and all(uuid in pdf and _is_page_list(pages) for uuid, pages in rendered.items())
        and isinstance(merge_baselines, dict)
        and all(
            uuid in pdf
            and isinstance(digest, str)
            and (not digest or (len(digest) == 32 and all(c in "0123456789abcdef" for c in digest)))
            for uuid, digest in merge_baselines.items()
        )
    )


class PendingWatch:
    """Keep converted pages and unfinished exports across watch cycles."""

    def __init__(self, backup_dir: Path):
        self.path = backup_dir / "pending.json"
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
            if not _valid_state(state):
                raise ValueError("Invalid pending watch state")
        except FileNotFoundError:
            state = {}
        except (ValueError, OSError, RecursionError) as exc:
            logging.warning("Could not load pending watch state from %s: %s", self.path, exc)
            try:
                self.path.replace(self.path.with_suffix(".json.corrupt"))
            except OSError as move_error:
                logging.warning("Could not move pending watch state aside: %s", move_error)
            state = {}
        self.pdf = state.get("pdf", {})
        self.markdown = state.get("markdown", {})
        self.rendered = state.get("rendered", {})
        self.merge_baselines = state.get("merge_baselines", {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                json.dump(
                    {
                        "pdf": self.pdf,
                        "markdown": self.markdown,
                        "rendered": self.rendered,
                        "merge_baselines": self.merge_baselines,
                    },
                    stream,
                )
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(self.path)
        finally:
            temp.unlink(missing_ok=True)

    def add_backup(self, notebooks: set[str], pages: dict[str, set[str] | None]) -> None:
        for uuid in notebooks:
            previous = self.pdf.get(uuid, [])
            changed = pages.get(uuid, set())
            self.pdf[uuid] = (
                sorted(set(previous) | changed)
                if previous is not None and changed is not None
                else None
            )
            if changed is None:
                self.rendered.pop(uuid, None)
            elif changed and uuid in self.rendered:
                self.rendered[uuid] = sorted(set(self.rendered[uuid]) - changed)
        if notebooks:
            self.save()

    def retain_notebooks(self, notebooks: set[str]) -> None:
        removed = (self.pdf.keys() | self.markdown.keys() | self.rendered.keys()) - notebooks
        if removed:
            for uuid in removed:
                self.pdf.pop(uuid, None)
                self.markdown.pop(uuid, None)
                self.rendered.pop(uuid, None)
                self.merge_baselines.pop(uuid, None)
            self.save()

    def restore_missing_pages(self, cache_dir: Path) -> None:
        missing = {
            uuid: {
                page for page in entry["pages"] if not (cache_dir / uuid / f"{page}.pdf").exists()
            }
            for uuid, entry in self.markdown.items()
            if uuid not in self.pdf
        }
        missing = {uuid: pages for uuid, pages in missing.items() if pages}
        self.add_backup(set(missing), missing)

    def finish_render(self, uuid: str, page: str) -> None:
        pages = self.rendered.setdefault(uuid, [])
        if page not in pages:
            pages.append(page)
            self.save()

    def merge_baseline(self, uuid: str, digest: str) -> str:
        # Preserve the comparison across an interruption after merging the PDF.
        if uuid not in self.merge_baselines:
            self.merge_baselines[uuid] = digest
            self.save()
        return self.merge_baselines[uuid]

    def finish_pdf(self, uuid: str, paths: list[Path], pdf_changed: bool) -> None:
        order = [path.stem for path in paths]
        changed = self.pdf.pop(uuid)
        self.merge_baselines.pop(uuid, None)
        rendered = self.rendered.pop(uuid, [])
        unfinished = set(self.markdown.get(uuid, {}).get("pages", []))
        if pdf_changed:
            if changed is None or (not changed and not rendered):
                unfinished.update(order)
            else:
                unfinished.update(changed)
                unfinished.update(rendered)
        remaining = [page for page in order if page in unfinished]
        if remaining:
            self.markdown[uuid] = {"order": order, "pages": remaining}
        else:
            self.markdown.pop(uuid, None)
        self.save()

    def finish_page(self, uuid: str, page: str) -> None:
        pages = self.markdown[uuid]["pages"]
        pages.remove(page)
        if not pages:
            del self.markdown[uuid]
        self.save()
