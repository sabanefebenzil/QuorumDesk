# QuorumDesk

**QuorumDesk** is an autonomous, open-source meeting and recording manager for Windows. Built with a modular JSON provider engine (`providers/`) and extensible language packs (`locales/`), it manages meeting lifecycles, participant whitelisting, cloud & local recording, session auto-renewal, and self-hosted static link portals without needing to recompile the application.

## Key Features
- **Modular Platform Engine:** Syncs selectors from GitHub (`providers/*.json`); supports Google Meet and Jitsi out of the box, with community-editable definitions.
- **Cloud & Local Recorder Bot:** Automates platform cloud recording or joins with an isolated secondary profile to record audio + video locally.
- **Smart Auto-Renewal:** Automatically creates a new room before 40/60-minute session limits expire and broadcasts the updated link.
- **Triple Shutdown Control:** Monitors participant counts, WhatsApp/Telegram/chat commands, and WebRTC media streams with verified meeting-end confirmation.
- **Access & Portal Integration:** Name-normalized participant whitelist, Telegram Bot notifications with error screenshots, and self-hosted VPS static link portal sync.
- **Extensible Localization:** Drop any `.json` file into `locales/` to add new interface languages.

## Developer
- **Author:** Şaban Efe Benzil
- **Website:** [sabanefebenzil.github.io](https://sabanefebenzil.github.io)
- **Email:** benzilsabanefe@gmail.com

## Code Signing Policy
Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).
All official release binaries are built directly from this public repository via GitHub Actions.

## Legal & Trademarks
- Licensed under the **GNU General Public License v3.0 (GPL-3.0)**.
- QuorumDesk is an independent open-source project. Google Meet, WhatsApp, Zoom, and Microsoft Teams are registered trademarks of their respective owners.
- Users are solely responsible for complying with applicable privacy and recording consent laws when using recording features.

---
**Free Palestine**