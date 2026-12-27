# Screen Guard

Screen Guard watches your webcam (or a local phone/IP camera stream) and instantly hides your screen when someone walks up behind you.

- **Instant screen actions:** Alt+Tab, switch to a specific app or window, minimize all windows, or lock your PC.
- **Custom watch zone:** drag a box on the live preview (for example, around your doorway) so your own movement at the desk never triggers it.
- **100% local & private:** every camera frame is processed in memory and immediately discarded. Nothing is recorded, saved, or sent anywhere. See [PRIVACY.md](PRIVACY.md).
- **Tray & global shortcuts:** runs quietly in the system tray with customizable global hotkeys (`Ctrl+Alt+H` to hide immediately, `Ctrl+Alt+P` to pause/resume).

---

## Install (Recommended — Works with Windows 11 Smart App Control)

Install the Microsoft-signed release from the **Microsoft Store**. Because Microsoft certifies and signs the MSIX package end to end, it runs cleanly on Windows 10 and Windows 11 with **Smart App Control** enabled and zero publisher warnings.

*(Maintainers: see [RELEASE.md](RELEASE.md) to publish the MSIX to the Microsoft Store for free.)*

---

## Run from Source (Development)

Requires **Windows 10/11** and **Python 3.11–3.13**.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe source\screenguard.py
```

Run the automated test suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## Build Production MSIX Package

The build pipeline packages Screen Guard as a **`--onedir`** PyInstaller app (no UPX packing, no `%TEMP%` extraction of unsigned DLLs) and packs it with `makepri.exe` and `makeappx.exe` into a Store-ready `.msix`:

```powershell
powershell -ExecutionPolicy Bypass -File msix\build_msix.ps1
```

Or double-click `Update ScreenGuard.cmd`.

- If the Windows SDK isn't installed locally, `build_msix.ps1` automatically fetches Microsoft's official signed `Microsoft.Windows.SDK.BuildTools` package into `.tools\winsdk\`.
- Output: `msix\out\ScreenGuard_<version>_x64.msix`.
- To sign with a local dev cert for local sideload testing (requires Windows Developer Mode):
  ```powershell
  powershell -ExecutionPolicy Bypass -File msix\build_msix.ps1 -TestSign
  ```

---

## Project Layout

```text
source/
  screenguard.py          Main application (MSIX & standalone aware)
  build/
    ScreenGuard.spec      Portable PyInstaller --onedir spec (upx=False)
    build.cmd             Reproducible local --onedir build script
    make_icon.py          Generates screenguard.ico and syncs version_info.txt
msix/
  AppxManifest.template.xml   Microsoft Store MSIX manifest template
  msix_config.json            Package Identity / Publisher metadata
  generate_assets.py          Generates all Store PNG tiles & targetsize icons
  render_manifest.py          Renders & validates AppxManifest.xml
  build_msix.ps1              End-to-end MSIX builder (PyInstaller + MakePri + MakeAppx)
tests/
  test_screenguard.py         Pytest suite (engine, settings, MSIX manifest & assets)
.github/workflows/
  build-msix.yml              GitHub Actions CI + tagged MSIX release builder
```

## License

[MIT](LICENSE)
