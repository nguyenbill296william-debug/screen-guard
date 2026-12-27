"""Generates screenguard.ico and keeps version_info.txt synced with screenguard.VERSION."""
from __future__ import annotations

import os
import sys
from pathlib import Path

BUILD_DIR = Path(__file__).resolve().parent
SOURCE_DIR = BUILD_DIR.parent
sys.path.insert(0, str(SOURCE_DIR))

from screenguard import APP_NAME, VERSION, draw_logo  # noqa: E402


def parse_version_tuple(version: str) -> tuple[int, int, int, int]:
    parts = [int(p) for p in version.split(".") if p.isdigit()]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4])  # type: ignore[return-value]


def write_icon(out_path: Path | None = None) -> Path:
    out = out_path or (BUILD_DIR / "screenguard.ico")
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    draw_logo(256).save(out, format="ICO", sizes=[(s, s) for s in sizes])
    return out


def write_version_info(out_path: Path | None = None) -> Path:
    out = out_path or (BUILD_DIR / "version_info.txt")
    v = parse_version_tuple(VERSION)
    content = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={v},
    prodvers={v},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName', '{APP_NAME}'),
        StringStruct('FileDescription', '{APP_NAME} - hides your screen when someone walks up'),
        StringStruct('FileVersion', '{VERSION}'),
        StringStruct('InternalName', 'ScreenGuard'),
        StringStruct('OriginalFilename', 'ScreenGuard.exe'),
        StringStruct('ProductName', '{APP_NAME}'),
        StringStruct('ProductVersion', '{VERSION}')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    out.write_text(content, encoding="utf-8")
    return out


if __name__ == "__main__":
    ico = write_icon()
    ver = write_version_info()
    print(f"wrote {ico}")
    print(f"wrote {ver} (version {VERSION})")
