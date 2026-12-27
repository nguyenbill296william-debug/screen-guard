"""Renders and validates AppxManifest.xml from msix_config.json, env vars, or CLI flags."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

MSIX_DIR = Path(__file__).resolve().parent
ROOT_DIR = MSIX_DIR.parent
SOURCE_DIR = ROOT_DIR / "source"

sys.path.insert(0, str(SOURCE_DIR))
from screenguard import VERSION as APP_VERSION  # noqa: E402

IDENTITY_RE = re.compile(r"^[A-Za-z0-9.-]{3,50}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+\.\d+$")


def normalize_msix_version(version: str) -> str:
    parts = [p for p in version.strip().split(".") if p]
    if not parts or not all(p.isdigit() for p in parts) or len(parts) > 4:
        raise ValueError(f"Invalid version {version!r}; expected numeric dot-separated version like '2.0.0'")
    while len(parts) < 4:
        parts.append("0")
    normalized = ".".join(parts[:4])
    if not VERSION_RE.match(normalized):
        raise ValueError(f"Invalid 4-part MSIX version: {normalized!r}")
    return normalized


def load_config(config_path: Path | None = None) -> dict[str, str]:
    base_path = config_path or (MSIX_DIR / "msix_config.json")
    cfg: dict[str, str] = json.loads(base_path.read_text(encoding="utf-8"))

    local_override = base_path.with_name("msix_config.local.json")
    if local_override.exists():
        cfg.update(json.loads(local_override.read_text(encoding="utf-8")))

    env_map = {
        "MSIX_IDENTITY_NAME": "identityName",
        "MSIX_PUBLISHER": "publisher",
        "MSIX_DISPLAY_NAME": "displayName",
        "MSIX_PUBLISHER_DISPLAY_NAME": "publisherDisplayName",
        "MSIX_DESCRIPTION": "description",
        "MSIX_ARCHITECTURE": "architecture",
        "MSIX_VERSION": "version",
    }
    for env_key, cfg_key in env_map.items():
        val = os.environ.get(env_key, "").strip()
        if val:
            cfg[cfg_key] = val

    return cfg


def render_manifest(
    output_path: Path,
    *,
    config_path: Path | None = None,
    template_path: Path | None = None,
    overrides: dict[str, str | None] | None = None,
) -> dict[str, str]:
    cfg = load_config(config_path)
    if overrides:
        for key, val in overrides.items():
            if val is not None and str(val).strip():
                cfg[key] = str(val).strip()

    version = normalize_msix_version(cfg.get("version") or APP_VERSION)
    identity_name = cfg["identityName"].strip()
    publisher = cfg["publisher"].strip()
    display_name = cfg["displayName"].strip()
    publisher_display = cfg["publisherDisplayName"].strip()
    description = cfg["description"].strip()
    arch = cfg.get("architecture", "x64").strip()
    min_win = cfg.get("minWindowsVersion", "10.0.19041.0").strip()
    max_win = cfg.get("maxWindowsVersionTested", "10.0.26100.0").strip()

    if not IDENTITY_RE.match(identity_name):
        raise ValueError(f"Invalid MSIX Identity Name: {identity_name!r}")
    if not publisher.startswith("CN="):
        raise ValueError(f"MSIX Publisher must start with 'CN=' (got {publisher!r})")
    if arch not in ("x64", "x86", "arm64", "neutral"):
        raise ValueError(f"Unsupported MSIX architecture: {arch!r}")

    tmpl = (template_path or (MSIX_DIR / "AppxManifest.template.xml")).read_text(encoding="utf-8")
    replacements = {
        "__IDENTITY_NAME__": escape(identity_name, {'"': "&quot;"}),
        "__PUBLISHER__": escape(publisher, {'"': "&quot;"}),
        "__VERSION__": escape(version, {'"': "&quot;"}),
        "__ARCHITECTURE__": escape(arch, {'"': "&quot;"}),
        "__DISPLAY_NAME__": escape(display_name, {'"': "&quot;"}),
        "__PUBLISHER_DISPLAY_NAME__": escape(publisher_display, {'"': "&quot;"}),
        "__DESCRIPTION__": escape(description, {'"': "&quot;"}),
        "__MIN_WINDOWS_VERSION__": escape(min_win, {'"': "&quot;"}),
        "__MAX_WINDOWS_VERSION_TESTED__": escape(max_win, {'"': "&quot;"}),
    }
    rendered = tmpl
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)

    if "__" in rendered:
        leftover = re.findall(r"__[A-Z0-9_]+__", rendered)
        if leftover:
            raise ValueError(f"Unreplaced placeholders in manifest: {leftover}")

    # Validate XML well-formedness
    ET.fromstring(rendered)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8")
    return {
        "identityName": identity_name,
        "publisher": publisher,
        "displayName": display_name,
        "publisherDisplayName": publisher_display,
        "version": version,
        "architecture": arch,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Render AppxManifest.xml for Screen Guard MSIX.")
    parser.add_argument("--out", type=Path, required=True, help="Output path for AppxManifest.xml")
    parser.add_argument("--config", type=Path, default=MSIX_DIR / "msix_config.json")
    parser.add_argument("--identity-name", default=None)
    parser.add_argument("--publisher", default=None)
    parser.add_argument("--publisher-display-name", default=None)
    parser.add_argument("--version", default=None)
    args = parser.parse_args()

    meta = render_manifest(
        args.out,
        config_path=args.config,
        overrides={
            "identityName": args.identity_name,
            "publisher": args.publisher,
            "publisherDisplayName": args.publisher_display_name,
            "version": args.version,
        },
    )
    print(json.dumps(meta))


if __name__ == "__main__":
    main()
