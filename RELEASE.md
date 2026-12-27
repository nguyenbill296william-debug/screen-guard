# Publishing Screen Guard to the Microsoft Store (Free — $0)

Publishing Screen Guard as an **MSIX** on the Microsoft Store lets **anyone on Windows 10 or Windows 11 install and run it with Smart App Control turned ON** — with zero publisher warnings and automatic updates — **without paying for a code-signing certificate**.

Microsoft certifies your `.msix` and re-signs the entire package (including bundled Python `.dll` and `.pyd` files) with Microsoft's own trusted certificate.

---

## Step 1 — Create a Free Individual Developer Account (One-Time)

1. Go to [storedeveloper.microsoft.com](https://storedeveloper.microsoft.com) and select **Individual developer (free)**.
2. Sign in with your Microsoft account and complete the government photo ID + selfie check (no credit card required).

---

## Step 2 — Reserve Your App Name & Copy Your Store Identity

1. In **Microsoft Partner Center** → **Apps and games** → **New product** → **MSIX or PWA app**.
2. Reserve your app name (for example, `Screen Guard`).
3. Open **Product management** → **Product Identity** and copy these 3 exact values:
   - **`Package/Identity/Name`** (e.g. `12345YourName.ScreenGuard`)
   - **`Package/Identity/Publisher`** (e.g. `CN=XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX`)
   - **`Package/Properties/PublisherDisplayName`** (your verified developer display name)

---

## Step 3 — Plug Your Store Identity Into the Project

Choose **either** option:

- **Option A (GitHub Actions — recommended):**  
  In your GitHub repo go to **Settings → Secrets and variables → Actions → Variables** and add:
  - `MSIX_IDENTITY_NAME`
  - `MSIX_PUBLISHER`
  - `MSIX_PUBLISHER_DISPLAY_NAME`

- **Option B (Local config):**  
  Update `msix/msix_config.json` (or create a gitignored `msix/msix_config.local.json`) with those 3 fields:
  ```json
  {
    "identityName": "12345YourName.ScreenGuard",
    "publisher": "CN=XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX",
    "publisherDisplayName": "Your Verified Display Name"
  }
  ```

---

## Step 4 — Build the Store-Ready `.msix`

- **Via GitHub Actions:** push a release tag (or trigger the **Build & Package MSIX** workflow manually):
  ```powershell
  git tag v2.0.0
  git push origin v2.0.0
  ```
  Download `ScreenGuard_2.0.0.0_x64.msix` from the GitHub Actions artifact or the GitHub Release.

- **Locally on Windows:**
  ```powershell
  powershell -ExecutionPolicy Bypass -File msix\build_msix.ps1
  ```
  The Store-ready **unsigned** `.msix` is created at `msix\out\ScreenGuard_2.0.0.0_x64.msix`.  
  *(Do **not** pass `-TestSign` for Store upload — Partner Center accepts unsigned MSIX packages and signs them with Microsoft's Store certificate.)*

---

## Step 5 — Submit in Partner Center

1. Start a new submission in Partner Center.
2. **Packages:** upload `ScreenGuard_2.0.0.0_x64.msix`.
3. **Properties → Privacy policy URL:** paste the link to `PRIVACY.md` in your GitHub repo:
   `https://github.com/<your-username>/ScreenGuard/blob/main/PRIVACY.md`
4. **Submission options → Notes for certification:** paste a brief explanation of `runFullTrust` and `webcam` so certification passes on the first try:
   > Screen Guard is a local desktop privacy utility that detects motion in front of the user's webcam and triggers a user-selected screen-hiding action (Alt+Tab, switch window, minimize all, or lock workstation).
   > - `runFullTrust` is required to register global keyboard shortcuts (`RegisterHotKey`), enumerate/activate desktop windows (`EnumWindows` / `SetForegroundWindow`), run in the system tray, and invoke `LockWorkStation`.
   > - `webcam` is required to read frames locally for motion detection; all frames are processed solely in memory and never recorded, stored, or transmitted.
5. Submit for certification (typically approved in 1–3 business days).

---

## Releasing Future Updates

1. Bump `VERSION` in `source/screenguard.py` (e.g. `"2.0.1"` — `version_info.txt` and `AppxManifest.xml` sync automatically to `2.0.1.0`).
2. Tag and push (`git tag v2.0.1 && git push origin v2.0.1`).
3. Upload the newly built `.msix` to Partner Center — existing Microsoft Store users update automatically.
