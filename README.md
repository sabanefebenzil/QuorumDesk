<p align="center">
  <img src="assets/quorumdesk.png" alt="QuorumDesk Logo" width="128" />
</p>

<h1 align="center">QuorumDesk</h1>

<p align="center">
  <strong>Autonomous Meeting, Recording &amp; Remote-Control Manager for Windows</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-2.1.0-blue.svg" alt="Version 2.1.0" />
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D4.svg" alt="Windows 10/11 x64" />
  <img src="https://img.shields.io/badge/python-3.12%2B-3776AB.svg" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/license-GPL--3.0-green.svg" alt="GPL-3.0 License" />
</p>

**QuorumDesk** is an autonomous, open-source Windows desktop application built with **PySide6 (Fluent Design)** and **Playwright**. It manages the full lifecycle of online meetings—room creation, link distribution, waiting-room admission with participant whitelisting, layout configuration, cloud & local recording, session auto-renewal, WebRTC idle detection, and safe PC shutdown—without requiring recompilation when platform selectors or languages change.

> **Note:** QuorumDesk is the completely rebuilt, modernized, and actively maintained successor to [`sabanefebenzil/meet_otomasyon`](https://github.com/sabanefebenzil/meet_otomasyon).

---

## Screenshots

| Dashboard | Meeting & Recording |
| :---: | :---: |
| ![Dashboard](assets/screenshots/dashboard.png) | ![Meeting](assets/screenshots/meeting.png) |

| Messaging & Integrations | Whitelist |
| :---: | :---: |
| ![Messaging](assets/screenshots/messaging.png) | ![Whitelist](assets/screenshots/whitelist.png) |

<p align="center">
  <strong>Settings</strong><br />
  <img src="assets/screenshots/settings.png" alt="Settings" width="720" />
</p>

---

## Key Features

- **Modular Platform Engine (`providers/`):** Uses JSON-based selector definitions (`google_meet.json`, `jitsi.json`) with optional GitHub auto-sync (`providers/manifest.json`), while preserving user-customized files (`"custom": true`).
- **Full Telegram Bot Remote Control & Alerts:**
  - Start/stop meetings, fetch the active link, request live screenshots (`/ss`) and logs (`/log`), toggle mic/camera, control cloud recording, send in-meeting chat messages (`/sohbet`), manage the whitelist on the fly (`/whitelist_ac`, `/whitelist_kapat` apply immediately during active sessions), and schedule or cancel PC shutdown—all from Telegram.
  - Supports group `@BotName` command normalization, isolated per-message error handling, instant `/kapat` acknowledgement, and automatic error screenshots.
  - Uses Playwright screenshot capture with an automatic Chromium **CDP (`Page.captureScreenshot`) fallback** and rotates old screenshots automatically.
- **Optional WhatsApp Web Integration:** Optionally broadcasts the meeting link to a WhatsApp Web group and monitors it for your shutdown keyword. Cancels sending safely if the target group cannot be verified, preventing messages from going to the wrong chat. *(Disabled by default; all links and controls are available via Telegram.)*
- **Smart Waiting Room & Whitelist:**
  - Supports the updated Google Meet **People** side panel and automatically closes the panel once pending requests are handled.
  - Uses **two-step stable coordinate verification** before clicking *Admit* / *Deny* to prevent misclicks during list shifts or toast animations.
  - Filters guests with Turkish `İ/I/ı` case-folding tolerance (`wait`, `deny`, or `notify_telegram` for unlisted users) and preserves portal-synced whitelist entries across live reloads.
- **Cloud & Local Recorder Bot:**
  - **Cloud Recording:** Safely opens the bottom toolbar menu (explicitly avoiding video tiles and the red *Leave call* button), starts platform cloud recording immediately or when the first participant joins, and cleanly stops & confirms it before closing the call.
  - **Local Recorder Bot:** Joins via an isolated secondary browser profile (or falls back to the host tab) to capture tab audio + video via `MediaRecorder` and transcode to `.mp4` using FFmpeg (`imageio-ffmpeg`).
- **Auto-Renewal for Time-Limited Calls:** Creates a new meeting room and broadcasts the updated link before 40/60-minute session limits expire, and alerts Telegram/Portal if a new room cannot be opened.
- **Triple Shutdown Control & OS Shutdown Guard:**
  - **False-Empty-Room Protection:** Reads the top-right participant badge and hidden toolbar `textContent`, excludes lobby/waiting users from active stage tile counts, cross-checks live inbound WebRTC traffic, and wakes the toolbar for a final confirmation before ending an empty room.
  - Monitors shutdown keywords (Telegram / Meet chat / optional WhatsApp) and WebRTC media/audio activity (`RTCPeerConnection` hook + chat check-in).
  - Enforces a configurable max session fuse (`0 = off`) and intercepts Windows shutdown (`WM_QUERYENDSESSION`) to finish recordings and end the call cleanly before the OS powers off.
- **Rotating File Logging:** Automatically writes timestamped diagnostics to `%LOCALAPPDATA%\QuorumDesk\logs\quorumdesk.log` (2 MB × 3 rotating backups), accessible directly from Telegram via `/log`.
- **Self-Hosted Static Link Portal (VPS):** Optional REST API integration (`/api/health`, `/api/meeting/update`, `/api/whitelist`) to publish active meeting links and sync whitelists.
- **Extensible Localization (`locales/`):** Ships with Turkish (`tr`) and English (`en`); drop in additional `.json` files to add new languages.

---

## Telegram Remote Commands

| Category | Commands |
| :--- | :--- |
| **Session** | `/baslat`, `/kapat`, `/yenile`, `/link` |
| **Diagnostics** | `/durum`, `/ss`, `/log` |
| **In-Meeting** | `/kayit_baslat`, `/kayit_durdur`, `/karo`, `/ses_ac`, `/ses_kapat`, `/kamera_ac`, `/kamera_kapat`, `/sohbet <message>`, `devam` |
| **Whitelist & PC** | `/izin <Name>`, `/izin_sil <Name>`, `/whitelist_ac`, `/whitelist_kapat`, `/pc_kapat`, `/pc_kapat_iptal` |

---

## Getting Started (From Source)

### Prerequisites
- **OS:** Windows 10 / Windows 11 (64-bit)
- **Python:** 3.12 or newer
- **Browser:** Google Chrome or Microsoft Edge installed on the system *(used by Playwright for persistent login profiles)*

### Installation & Run
```powershell
git clone https://github.com/sabanefebenzil/QuorumDesk.git
cd QuorumDesk
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.pyw
```

> **First-Time Setup:** Open the **Hesap Bağlantıları** tab in QuorumDesk to sign into your Google account (and optionally WhatsApp Web) once. Sessions are stored locally under `%LOCALAPPDATA%\QuorumDesk\profiles`.

---

## Building the Windows Installer

QuorumDesk uses **PyInstaller** and **Inno Setup 6 / 7** (automated via [`.github/workflows/release.yml`](.github/workflows/release.yml)):

```powershell
pip install pyinstaller
pyinstaller --clean --noconfirm build.spec
```

Then compile [`installer/QuorumDesk.iss`](installer/QuorumDesk.iss) with Inno Setup to generate `release_output/QuorumDesk-Setup-2.1.0.exe`.

---

## Project Structure

```text
QuorumDesk/
├── main.pyw                  # Application entry point, logging setup & single-instance lock
├── build.spec                # Primary PyInstaller spec (used in CI releases)
├── QuorumDesk.spec           # Local PyInstaller spec
├── requirements.txt          # Python dependencies
├── assets/                   # Application icons, logo & README screenshots
├── core/                     # Config, i18n, paths, provider manager, Win32 & shutdown guard
├── engine/                   # Playwright automation, WebRTC monitor, whitelist, local recorder
├── integrations/             # Telegram Bot API & self-hosted VPS portal clients
├── ui/                       # FluentWindow shell, custom cards, and settings pages
├── providers/                # Platform selector definitions (google_meet.json, jitsi.json)
├── locales/                  # Language packs (tr.json, en.json)
└── installer/                # Inno Setup installer script (QuorumDesk.iss)
```

---

## Developer

- **Author:** Şaban Efe Benzil
- **Website:** [sabanefebenzil.github.io](https://sabanefebenzil.github.io)
- **Email:** benzilsabanefe@gmail.com

## Code Signing Policy

Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).  
All official release binaries are built directly from this public repository via GitHub Actions.

## Legal & Trademarks

- Licensed under the **GNU General Public License v3.0 (GPL-3.0)** — see [`LICENSE`](LICENSE).
- QuorumDesk is an independent open-source project. Google Meet, WhatsApp, Zoom, and Microsoft Teams are registered trademarks of their respective owners.
- Users are solely responsible for complying with applicable privacy and recording consent laws when using recording features.

---

**Free Palestine**