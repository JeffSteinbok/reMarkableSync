"""Interpret the tablet's notebook metadata."""


def is_trashed(uuid: str, metadata_by_uuid: dict[str, dict]) -> bool:
    """Return whether this item or any ancestor is in the tablet's trash."""
    visited = set()
    while isinstance(uuid, str) and uuid and uuid not in visited:
        if uuid == "trash":
            return True
        visited.add(uuid)
        metadata = metadata_by_uuid.get(uuid, {})
        if metadata.get("deleted") is True:
            return True
        uuid = metadata.get("parent", "")
    return False
