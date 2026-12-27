"""Automated unit and packaging tests for Screen Guard."""
from __future__ import annotations

import json
import queue
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT_DIR / "source"
MSIX_DIR = ROOT_DIR / "msix"

sys.path.insert(0, str(SOURCE_DIR))
sys.path.insert(0, str(MSIX_DIR))

import generate_assets  # noqa: E402
import render_manifest  # noqa: E402
import screenguard as sg  # noqa: E402


class FakeCamera:
    """Deterministic in-memory camera feeding static frames followed by motion frames."""

    def __init__(self, switch_to_motion_after: float = 0.08):
        self._start = time.monotonic()
        self._switch_after = switch_to_motion_after
        self._base = np.full((240, 320, 3), 40, dtype=np.uint8)
        self._moved = self._base.copy()
        self._moved[40:200, 60:260] = 230
        self.released = False

    def read(self):
        time.sleep(0.01)
        if time.monotonic() - self._start >= self._switch_after:
            return True, self._moved.copy()
        return True, self._base.copy()

    def release(self):
        self.released = True


def test_settings_roundtrip_and_sanitization(tmp_path, monkeypatch):
    monkeypatch.setattr(sg, "data_dir", lambda: str(tmp_path))

    s, first_run = sg.Settings.load()
    assert first_run is True
    assert s.action == "alt_tab"

    s.action = "app"
    s.target_app = "chrome.exe"
    s.trigger_percent = 4.5
    s.zone = [0.1, 0.2, 0.8, 0.9]
    s.save()

    loaded, first_run2 = sg.Settings.load()
    assert first_run2 is False
    assert loaded.action == "app"
    assert loaded.target_app == "chrome.exe"
    assert loaded.trigger_percent == 4.5
    assert loaded.zone == [0.1, 0.2, 0.8, 0.9]

    # Corrupt action and degenerate zone fall back safely
    Path(sg.Settings.path()).write_text(
        json.dumps({"action": "invalid_action", "zone": [0.5, 0.5, 0.5, 0.5]}),
        encoding="utf-8",
    )
    sanitized, _ = sg.Settings.load()
    assert sanitized.action == "alt_tab"
    assert sanitized.zone == [0.0, 0.0, 1.0, 1.0]


def test_hotkey_parse_and_format():
    parsed = sg.parse_hotkey("Ctrl+Alt+H")
    assert parsed == (sg.MOD_CONTROL | sg.MOD_ALT, ord("H"))
    assert sg.format_hotkey(*parsed) == "Ctrl+Alt+H"
    assert sg.parse_hotkey("") is None
    assert sg.parse_hotkey("Ctrl+NotARealKey") is None


def test_zone_and_slider_math():
    assert sg.zone_pixels([0.0, 0.0, 1.0, 1.0], 320, 240) == (0, 0, 320, 240)
    x1, y1, x2, y2 = sg.zone_pixels([0.99, 0.99, 1.0, 1.0], 320, 240)
    assert x2 > x1 and y2 > y1 and x2 <= 320 and y2 <= 240

    for pct in (0.3, 1.0, 2.0, 8.5, 25.0):
        pos = sg.trigger_to_slider(pct)
        assert abs(sg.slider_to_trigger(pos) - pct) < 1e-6


def test_data_dir_unpackaged_vs_packaged(tmp_path, monkeypatch):
    appdata = tmp_path / "Roaming"
    local = tmp_path / "Local"
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    monkeypatch.setattr(sg, "_PACKAGE_FAMILY_NAME", "")
    assert sg.is_packaged() is False
    unpackaged = Path(sg.data_dir())
    assert unpackaged == appdata / sg.APP_ID
    assert unpackaged.is_dir()

    monkeypatch.setattr(sg, "_PACKAGE_FAMILY_NAME", "TestPub.ScreenGuard_abc123")
    assert sg.is_packaged() is True
    packaged = Path(sg.data_dir())
    assert packaged == local / "Packages" / "TestPub.ScreenGuard_abc123" / "LocalState"
    assert packaged.is_dir()


def test_engine_detects_motion_and_triggers_action(monkeypatch):
    monkeypatch.setattr(sg, "CAMERA_WARMUP", 0.02)
    s = sg.Settings(
        arm_delay=0.0,
        quiet_to_rearm=0.02,
        cooldown=0.1,
        trigger_percent=2.0,
        pixel_threshold=20,
    )
    events: queue.Queue = queue.Queue()
    triggered: list[str] = []
    cam = FakeCamera(switch_to_motion_after=0.12)

    engine = sg.Engine(
        s,
        events,
        opener=lambda _src: cam,
        action=lambda _settings: (triggered.append("hidden") or "hidden"),
    )
    engine.set_source(("cam", "Fake", 0))
    engine.set_guarding(True)
    engine.start()
    try:
        deadline = time.monotonic() + 3.0
        while not triggered and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        engine.stop()
        engine.join(timeout=2.0)

    assert triggered == ["hidden"]
    assert cam.released is True


def test_msix_manifest_render_and_validation(tmp_path):
    out = tmp_path / "AppxManifest.xml"
    meta = render_manifest.render_manifest(
        out,
        overrides={
            "identityName": "12345Example.ScreenGuard",
            "publisher": "CN=11111111-2222-3333-4444-555555555555",
            "publisherDisplayName": "Alice & Bob Labs",
            "version": "2.0.0",
        },
    )
    assert meta["version"] == "2.0.0.0"

    root = ET.fromstring(out.read_text(encoding="utf-8"))
    ns = {
        "m": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
        "desktop": "http://schemas.microsoft.com/appx/manifest/desktop/windows10",
        "rescap": "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities",
    }
    ident = root.find("m:Identity", ns)
    assert ident is not None
    assert ident.attrib["Name"] == "12345Example.ScreenGuard"
    assert ident.attrib["Version"] == "2.0.0.0"
    assert ident.attrib["ProcessorArchitecture"] == "x64"

    pub_display = root.find("m:Properties/m:PublisherDisplayName", ns)
    assert pub_display is not None and pub_display.text == "Alice & Bob Labs"

    startup = root.find(".//desktop:StartupTask", ns)
    assert startup is not None
    assert startup.attrib["TaskId"] == sg.STARTUP_TASK_ID

    assert root.find(".//rescap:Capability[@Name='runFullTrust']", ns) is not None
    assert root.find(".//m:DeviceCapability[@Name='webcam']", ns) is not None

    with pytest.raises(ValueError):
        render_manifest.render_manifest(
            tmp_path / "bad.xml",
            overrides={"publisher": "MissingCommonName"},
        )


def test_msix_assets_within_store_limits(tmp_path):
    files = generate_assets.generate_all(tmp_path)
    assert len(files) == 45  # 6 scaled assets * 5 scales + 5 target sizes * 3 variants
    for f in files:
        assert f.exists()
        assert 0 < f.stat().st_size <= generate_assets.MAX_STORE_ASSET_BYTES
