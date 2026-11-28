import copy
import json
import threading
from typing import Any, Dict

from core.paths import GITHUB_REPO, get_default_recordings_dir, get_settings_path

DEFAULT_CONFIG: Dict[str, Any] = {
    # Genel & Arayüz
    "language": "tr",
    "theme": "dark",  # "dark" | "light" | "system"
    "sidebar_collapsed": False,
    "provider_id": "google_meet",
    "remote_providers_url": f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/providers/manifest.json",
    "auto_sync_providers": True,
    "check_updates_on_start": True,
    "meeting_layout_mode": "tiled",        # "auto" | "tiled" (Karo eski) | "spotlight" (Odak) | "sidebar" (Kenar çubuğu)
    "hide_tiles_without_video": False,     # Videosu olmayan karoları gizle

    # Başlangıç & Toplantı Hazırlığı
    "run_on_windows_startup": False,
    "auto_start_countdown_sec": 0,
    "mute_mic_on_join": True,
    "mute_cam_on_join": True,
    "fullscreen_mode": True,
    "auto_tiled_layout": True,
    "dismiss_chrome_infobar": True,

    # Bulut Kaydı (Google Meet vb.)
    "cloud_recording_enabled": False,
    "cloud_recording_trigger": "first_participant",  # "immediate" | "first_participant"
    "stop_cloud_recording_before_end": True,

    # Yerel Kayıt Botu (Recorder Bot - 2. Hesap)
    "recorder_bot_enabled": False,
    "recorder_bot_name": "QuorumDesk Recorder",
    "recorder_output_dir": str(get_default_recordings_dir()),
    "recorder_send_disclaimer": True,
    "recorder_disclaimer_text": "Bu toplantı kaydedilmektedir / This meeting is being recorded.",
    "recorder_legal_accepted": False,

    # Süre Limiti Yenileme (40 / 60 dk)
    "auto_renew_enabled": False,
    "auto_renew_limit_min": 60,
    "auto_renew_lead_min": 2,

    # Üçlü Kapanma Kontrolü & Emniyet Sigortası
    "shutdown_pc_on_end": True,
    "shutdown_keyword": "!kapat",
    "monitor_participant_count": True,
    "empty_room_grace_sec": 120,
    "monitor_webrtc": True,
    "webrtc_idle_sec": 600,
    "webrtc_prompt_grace_sec": 120,
    "max_session_hours": 4.0,

    # WhatsApp Web
    "whatsapp_enabled": True,
    "whatsapp_group_name": "",
    "whatsapp_message_template": "Toplantı başladı, katılmak için tıklayın:\n{link}",
    "whatsapp_keep_open_for_commands": True,

    # Telegram Bot
    "telegram_enabled": False,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "telegram_send_error_screenshots": True,

    # Sabit Link Portalı (Self-Hosted VPS)
    "portal_enabled": False,
    "portal_api_url": "",
    "portal_api_token": "",
    "portal_sync_whitelist": False,

    # İzinli Katılımcı Listesi (Whitelist)
    "whitelist_enabled": False,
    "whitelist_names": [],
    "whitelist_unknown_action": "wait",  # "wait" | "deny" | "notify_telegram"
}


class ConfigManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._path = get_settings_path()
        self._data: Dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self) -> Dict[str, Any]:
        with self._lock:
            self._data = copy.deepcopy(DEFAULT_CONFIG)
            if self._path.exists():
                try:
                    with self._path.open("r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        self._data.update(loaded)
                except Exception:
                    pass
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._path.with_suffix(".tmp")
            with tmp_path.open("w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            tmp_path.replace(self._path)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any, autosave: bool = True) -> None:
        with self._lock:
            self._data[key] = value
            if autosave:
                self.save()

    def update(self, values: Dict[str, Any], autosave: bool = True) -> None:
        with self._lock:
            self._data.update(values)
            if autosave:
                self.save()

    def all(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)