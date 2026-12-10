"""Remove Inno Setup's ProductVersion padding before checksum or signing."""

import argparse
import struct
from pathlib import Path

import pefile


def normalize_product_version(installer: Path, expected: str) -> None:
    with pefile.PE(str(installer), fast_load=True) as executable:
        if executable.OPTIONAL_HEADER.DATA_DIRECTORY[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]
        ].Size:
            raise ValueError("ProductVersion must be normalized before signing")
        executable.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
        )
        tables = [
            table
            for resource in executable.FileInfo
            for info in resource
            if info.Key == b"StringFileInfo"
            for table in info.StringTable
            if b"ProductVersion" in table.entries
        ]
        if len(tables) != 1:
            raise ValueError(f"Expected one ProductVersion resource, found {len(tables)}")
        table = tables[0]
        current = table.entries[b"ProductVersion"].decode("utf-8")
        if current.rstrip(" ") != expected:
            raise ValueError(f"Expected ProductVersion {expected!r}, got {current!r}")
        if current == expected:
            return
        key_offset, value_offset = table.entries_offsets[b"ProductVersion"]

    # The fixed-width Inno Setup field is space-padded. Keep the resource and
    # overlay offsets intact and shorten only the string value within the entry.
    value = expected.encode("utf-16-le") + b"\0\0"
    with installer.open("r+b") as stream:
        stream.seek(key_offset - 4)  # wValueLength, before wType and the key
        stream.write(struct.pack("<H", len(value) // 2))
        stream.seek(value_offset)
        stream.write(value.ljust((len(current) + 1) * 2, b"\0"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", type=Path)
    parser.add_argument("version")
    args = parser.parse_args()
    normalize_product_version(args.installer, args.version)
