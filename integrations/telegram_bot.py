import logging
from pathlib import Path
from typing import List, Optional, Tuple

import requests

from core.paths import APP_NAME

logger = logging.getLogger(APP_NAME)


class TelegramBotClient:
    def __init__(self, token: str, chat_id: str) -> None:
        self.token = (token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self._last_update_id: Optional[int] = None

    def is_configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.token}/{method}"

    def send_message(self, text: str, parse_mode: str = "HTML") -> bool:
        if not self.is_configured():
            return False
        try:
            resp = requests.post(
                self._api_url("sendMessage"),
                json={
                    "chat_id": self.chat_id,
                    "text": text,
                    "parse_mode": parse_mode,
                    "disable_web_page_preview": True,
                },
                timeout=10,
            )
            if resp.status_code == 200 and resp.json().get("ok"):
                return True
            logger.warning("Telegram mesajı gönderilemedi: %s", resp.text[:200])
        except Exception as exc:
            logger.warning("Telegram send_message hatası: %s", exc)
        return False

    def send_photo(self, photo_path: Path, caption: str = "") -> bool:
        """Hata anında ekran görüntüsünü (Kara Kutu) Telegram'a gönderir."""
        if not self.is_configured() or not photo_path.exists():
            return False
        try:
            with photo_path.open("rb") as img:
                resp = requests.post(
                    self._api_url("sendPhoto"),
                    data={
                        "chat_id": self.chat_id,
                        "caption": caption[:1024],
                    },
                    files={"photo": img},
                    timeout=20,
                )
            if resp.status_code == 200 and resp.json().get("ok"):
                return True
            logger.warning("Telegram fotoğrafı gönderilemedi: %s", resp.text[:200])
        except Exception as exc:
            logger.warning("Telegram send_photo hatası: %s", exc)
        return False

    def test_connection(self) -> Tuple[bool, str]:
        if not self.is_configured():
            return False, "Token veya Chat ID boş."
        try:
            me = requests.get(self._api_url("getMe"), timeout=8).json()
            if not me.get("ok"):
                return False, me.get("description", "Geçersiz Bot Token.")
            bot_user = me.get("result", {}).get("username", "bot")
            sent = self.send_message(
                f"<b>QuorumDesk</b> bağlantı testi başarılı. (@{bot_user})"
            )
            if sent:
                return True, f"Test mesajı gönderildi (@{bot_user})."
            return False, "Bot doğrulandı ancak Chat ID'ye mesaj gönderilemedi."
        except Exception as exc:
            return False, str(exc)

    def flush_old_updates(self) -> None:
        """Toplantı başlamadan önce kuyruktaki eski mesajları atlar."""
        if not self.is_configured():
            return
        try:
            resp = requests.get(
                self._api_url("getUpdates"),
                params={"timeout": 0, "limit": 100},
                timeout=8,
            )
            if resp.status_code == 200:
                results = resp.json().get("result", [])
                if results:
                    self._last_update_id = results[-1]["update_id"]
        except Exception as exc:
            logger.warning("Telegram eski güncellemeler temizlenemedi: %s", exc)

    def poll_new_messages(self) -> List[str]:
        """Yalnızca yapılandırılmış Chat ID'den gelen yeni metin mesajlarını döndürür."""
        if not self.is_configured():
            return []
        messages: List[str] = []
        try:
            params = {"timeout": 0, "limit": 20}
            if self._last_update_id is not None:
                params["offset"] = self._last_update_id + 1

            resp = requests.get(self._api_url("getUpdates"), params=params, timeout=8)
            if resp.status_code != 200:
                return []

            for item in resp.json().get("result", []):
                self._last_update_id = item["update_id"]
                msg = item.get("message") or item.get("channel_post") or {}
                chat_id = str(msg.get("chat", {}).get("id", ""))
                text = (msg.get("text") or "").strip()
                if chat_id == self.chat_id and text:
                    messages.append(text)
        except Exception as exc:
            logger.debug("Telegram poll hatası: %s", exc)
        return messages