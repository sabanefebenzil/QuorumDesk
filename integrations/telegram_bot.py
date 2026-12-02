import logging
import re
import time
from pathlib import Path
from typing import List, Optional, Tuple

import requests

from core.paths import APP_NAME

logger = logging.getLogger(APP_NAME)

_CMD_MENTION_RE = re.compile(r"^(/[a-zA-Z0-9_]+)@[a-zA-Z0-9_]+(?=\s|$)")


class TelegramBotClient:
    def __init__(self, token: str, chat_id: str) -> None:
        self.token = (token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self._last_update_id: Optional[int] = None
        self._session = requests.Session()
        self._last_poll_err_ts: float = 0.0
        self._last_mismatch_ts: float = 0.0

    def is_configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.token}/{method}"

    def _log_poll_error(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_poll_err_ts >= 30.0:
            self._last_poll_err_ts = now
            logger.warning(message)

    def send_message(self, text: str, parse_mode: str = "HTML") -> bool:
        if not self.is_configured():
            return False
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode

        try:
            resp = self._session.post(self._api_url("sendMessage"), json=payload, timeout=10)
            if resp.status_code == 200 and resp.json().get("ok"):
                return True

            # HTML etiket hatasında mesajı kaybetmemek için düz metinle tekrar dene
            if parse_mode and resp.status_code == 400 and "parse entities" in resp.text.lower():
                payload.pop("parse_mode", None)
                retry = self._session.post(self._api_url("sendMessage"), json=payload, timeout=10)
                if retry.status_code == 200 and retry.json().get("ok"):
                    return True

            logger.warning("Telegram mesajı gönderilemedi (%s): %s", resp.status_code, resp.text[:200])
        except Exception as exc:
            logger.warning("Telegram send_message hatası: %s", exc)
        return False

    def send_photo(self, photo_path: Path, caption: str = "") -> bool:
        """Hata veya canlı ekran görüntüsünü Telegram'a gönderir."""
        if not self.is_configured() or not photo_path.exists():
            return False
        try:
            with photo_path.open("rb") as img:
                resp = self._session.post(
                    self._api_url("sendPhoto"),
                    data={"chat_id": self.chat_id, "caption": caption[:1024]},
                    files={"photo": img},
                    timeout=20,
                )
            if resp.status_code == 200 and resp.json().get("ok"):
                return True
            logger.warning("Telegram fotoğrafı gönderilemedi (%s): %s", resp.status_code, resp.text[:200])
        except Exception as exc:
            logger.warning("Telegram send_photo hatası: %s", exc)
        return False

    def test_connection(self) -> Tuple[bool, str]:
        if not self.is_configured():
            return False, "Token veya Chat ID boş."
        try:
            me = self._session.get(self._api_url("getMe"), timeout=8).json()
            if not me.get("ok"):
                return False, me.get("description", "Geçersiz Bot Token.")
            bot_user = me.get("result", {}).get("username", "bot")
            sent = self.send_message(f"<b>QuorumDesk</b> bağlantı testi başarılı. (@{bot_user})")
            if sent:
                return True, f"Test mesajı gönderildi (@{bot_user})."
            return False, "Bot doğrulandı ancak Chat ID'ye mesaj gönderilemedi."
        except Exception as exc:
            return False, str(exc)

    def flush_old_updates(self) -> None:
        """Aktif webhook varsa temizler ve kuyruktaki eski mesajları tek seferde atlar."""
        if not self.is_configured():
            return
        try:
            self._session.post(
                self._api_url("deleteWebhook"),
                json={"drop_pending_updates": False},
                timeout=6,
            )
        except Exception:
            pass

        try:
            resp = self._session.get(
                self._api_url("getUpdates"),
                params={"offset": -1, "timeout": 0, "limit": 1},
                timeout=8,
            )
            if resp.status_code == 200:
                results = resp.json().get("result", [])
                if results:
                    self._last_update_id = results[-1]["update_id"]
            else:
                self._log_poll_error(
                    f"Telegram flush_old_updates HTTP {resp.status_code}: {resp.text[:180]}"
                )
        except Exception as exc:
            logger.warning("Telegram eski güncellemeler temizlenemedi: %s", exc)

    def poll_new_messages(self) -> List[str]:
        """Yalnızca yapılandırılmış Chat ID'den gelen yeni metin mesajlarını döndürür."""
        if not self.is_configured():
            return []

        messages: List[str] = []
        try:
            params = {
                "timeout": 0,
                "limit": 20,
                "allowed_updates": '["message","edited_message","channel_post"]',
            }
            if self._last_update_id is not None:
                params["offset"] = self._last_update_id + 1

            resp = self._session.get(self._api_url("getUpdates"), params=params, timeout=8)
            if resp.status_code != 200:
                self._log_poll_error(
                    f"Telegram getUpdates HTTP {resp.status_code}: {resp.text[:180]}"
                )
                return []

            for item in resp.json().get("result", []):
                self._last_update_id = item["update_id"]
                msg = (
                    item.get("message")
                    or item.get("edited_message")
                    or item.get("channel_post")
                    or {}
                )
                if not msg:
                    continue

                chat_id = str(msg.get("chat", {}).get("id", ""))
                migrated_to = msg.get("migrate_to_chat_id")
                if migrated_to and chat_id == self.chat_id:
                    self.chat_id = str(migrated_to)
                    logger.info("Telegram grubu süpergruba taşındı; yeni Chat ID: %s", self.chat_id)

                text = (msg.get("text") or "").strip()
                if not text:
                    continue

                if chat_id != self.chat_id:
                    now = time.monotonic()
                    if now - self._last_mismatch_ts >= 15.0:
                        self._last_mismatch_ts = now
                        logger.warning(
                            "Telegram mesajı farklı Chat ID'den geldiği için yok sayıldı (gelen: %s, kayıtlı: %s).",
                            chat_id,
                            self.chat_id,
                        )
                    continue

                # Grup komutlarındaki @BotAdi ekini temizle (örn: /durum@Bot -> /durum)
                normalized = _CMD_MENTION_RE.sub(r"\1", text)
                messages.append(normalized)
        except Exception as exc:
            self._log_poll_error(f"Telegram poll hatası: {exc}")
        return messages