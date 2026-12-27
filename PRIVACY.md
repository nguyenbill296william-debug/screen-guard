# Privacy Policy — Screen Guard

*Last updated: December 2026*

Screen Guard is designed to protect your privacy locally on your device.

## Camera Data
- Screen Guard accesses your selected webcam or local IP camera stream **solely** to detect motion in real time and trigger your chosen screen-hiding action.
- All video frames are processed **100% locally in memory** on your device.
- Screen Guard **never records, saves, uploads, shares, or transmits** any video, photos, biometric data, or camera frames anywhere.

## Network Access
- Screen Guard does not contain analytics, telemetry, ads, or crash reporting services.
- Network connections are only made if you explicitly configure a local IP/phone camera stream URL (for example, `http://192.168.x.x:8080/video`), and only directly to the URL you enter.

## Local Storage
- Screen Guard stores your configuration (`settings.json`) and local diagnostic logs (`screenguard.log`) exclusively on your device:
  - **Microsoft Store (MSIX) install:** `%LOCALAPPDATA%\Packages\<PackageFamilyName>\LocalState` (automatically removed when you uninstall the app).
  - **Standalone install:** `%APPDATA%\ScreenGuard`.
- Diagnostic logs contain timestamps, camera connection status, and motion trigger events — never camera images or personal media.

## Third-Party Sharing
- We do not collect, sell, rent, or share any personal data with third parties.

## Contact
- For privacy questions or support, please open an issue in the Screen Guard GitHub repository.
