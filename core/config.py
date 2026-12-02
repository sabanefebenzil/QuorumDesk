import copy
import json
import logging
import math
import os
import shutil
import threading
from typing import Any, Dict, Tuple, Type

from core.paths import APP_NAME, GITHUB_REPO, get_default_recordings_dir, get_settings_path

logger = logging.getLogger(APP_NAME)

DEFAULT_CONFIG: Dict[str, Any] = {
    # Genel & Arayüz
    "language": "tr",
    "theme": "dark",  # "dark" | "light" | "system"
    "sidebar_collapsed": False,
    "provider_id": "google_meet",
    "remote_providers_url": f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/providers/manifest.json",
    "auto_sync_providers": True,
    "check_updates_on_start": True,
    "meeting_layout_mode": "tiled",        # "auto" | "tiled" | "spotlight" | "sidebar"
    "hide_tiles_without_video": False,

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

    # WhatsApp Web (İsteğe bağlı)
    "whatsapp_enabled": False,
    "whatsapp_group_name": "",
    "whatsapp_message_template": "Toplantı başladı, katılmak için tıklayın:\n{link}",
    "whatsapp_keep_open_for_commands": True,

    # Telegram Bot
    "telegram_enabled": False,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "telegram_send_error_screenshots": True,
    "telegram_full_control": True,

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

_NUMERIC_BOUNDS: Dict[str, Tuple[Type, float, float]] = {
    "auto_start_countdown_sec": (int, 0, 3600),
    "auto_renew_limit_min": (int, 5, 1440),
    "auto_renew_lead_min": (int, 1, 60),
    "empty_room_grace_sec": (int, 10, 3600),
    "webrtc_idle_sec": (int, 30, 7200),
    "webrtc_prompt_grace_sec": (int, 15, 600),
    "max_session_hours": (float, 0.25, 24.0),
}

_ENUM_OPTIONS: Dict[str, Tuple[str, ...]] = {
    "theme": ("dark", "light", "system"),
    "meeting_layout_mode": ("auto", "tiled", "spotlight", "sidebar"),
    "cloud_recording_trigger": ("immediate", "first_participant"),
    "whitelist_unknown_action": ("wait", "deny", "notify_telegram"),
}


def _sanitize_config(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Eksik, yanlış tipli veya tehlikeli sınır dışı ayar değerlerini güvenli aralığa çeker."""
    data = copy.deepcopy(DEFAULT_CONFIG)
    data.update(raw)

    for key, default_val in DEFAULT_CONFIG.items():
        val = data.get(key, default_val)

        if key in _NUMERIC_BOUNDS:
            typ, lo, hi = _NUMERIC_BOUNDS[key]
            if isinstance(val, bool):
                data[key] = default_val
            else:
                try:
                    num = float(val)
                    if not math.isfinite(num):
                        data[key] = default_val
                    elif key == "max_session_hours" and num <= 0:
                        data[key] = 0.0
                    else:
                        data[key] = typ(max(lo, min(hi, typ(num))))
                except (TypeError, ValueError):
                    data[key] = default_val
        elif isinstance(default_val, bool):
            if not isinstance(val, bool):
                data[key] = default_val
        elif isinstance(default_val, list):
            if isinstance(val, list):
                data[key] = [str(item).strip() for item in val if str(item).strip()]
            else:
                data[key] = list(default_val)
        elif isinstance(default_val, str):
            if not isinstance(val, str):
                data[key] = default_val
            elif key in _ENUM_OPTIONS and val not in _ENUM_OPTIONS[key]:
                data[key] = default_val

    if data["auto_renew_lead_min"] >= data["auto_renew_limit_min"]:
        data["auto_renew_lead_min"] = max(1, data["auto_renew_limit_min"] - 1)

    if not data["recorder_output_dir"].strip():
        data["recorder_output_dir"] = str(get_default_recordings_dir())

    data["shutdown_keyword"] = data["shutdown_keyword"].strip()
    return data


class ConfigManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._path = get_settings_path()
        self._data: Dict[str, Any] = {}
        self.load()

    def load(self) -> Dict[str, Any]:
        with self._lock:
            loaded: Dict[str, Any] = {}
            if self._path.exists():
                try:
                    with self._path.open("r", encoding="utf-8") as f:
                        parsed = json.load(f)
                    if isinstance(parsed, dict):
                        loaded = parsed
                except Exception as exc:
                    logger.warning("Ayar dosyası okunamadı (%s), varsayılanlara dönülüyor: %s", self._path, exc)
                    try:
                        shutil.copy2(self._path, self._path.with_suffix(".json.corrupt"))
                    except Exception as copy_exc:
                        logger.warning("Bozuk ayar dosyası yedeklenemedi: %s", copy_exc)
            self._data = _sanitize_config(loaded)
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._path.with_suffix(".tmp")
            try:
                with tmp_path.open("w", encoding="utf-8") as f:
                    json.dump(self._data, f, ensure_ascii=False, indent=2, allow_nan=False)
                    f.flush()
                    os.fsync(f.fileno())
                tmp_path.replace(self._path)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            val = self._data.get(key, default)
            return copy.deepcopy(val) if isinstance(val, (dict, list)) else val

    def set(self, key: str, value: Any, autosave: bool = True) -> None:
        self.update({key: value}, autosave=autosave)

    def update(self, values: Dict[str, Any], autosave: bool = True) -> None:
        with self._lock:
            merged = copy.deepcopy(self._data)
            merged.update(values)
            if "auto_tiled_layout" in values and "meeting_layout_mode" not in values:
                merged["meeting_layout_mode"] = "tiled" if values["auto_tiled_layout"] else "auto"
            self._data = _sanitize_config(merged)
            if autosave:
                self.save()

    def all(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)