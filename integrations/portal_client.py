import logging
from typing import List, Tuple

import requests

from core.paths import APP_NAME

logger = logging.getLogger(APP_NAME)


class PortalClient:
    def __init__(self, base_url: str, api_token: str) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_token = (api_token or "").strip()

    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_token)

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def test_connection(self) -> Tuple[bool, str]:
        if not self.is_configured():
            return False, "Portal adresi veya API anahtarı boş."
        try:
            resp = requests.get(
                f"{self.base_url}/api/health",
                headers=self._headers(),
                timeout=8,
            )
            if resp.status_code == 200:
                return True, "Portal bağlantısı ve API anahtarı doğrulandı."
            if resp.status_code in (401, 403):
                return False, "API anahtarı geçersiz (Yetkisiz erişim)."
            return False, f"Portal yanıt kodu: HTTP {resp.status_code}"
        except Exception as exc:
            return False, str(exc)

    def update_meeting_link(self, link: str, provider_id: str = "google_meet") -> bool:
        """Aktif toplantı bağlantısını Oracle VPS portalına bildirir."""
        if not self.is_configured():
            return False
        try:
            resp = requests.post(
                f"{self.base_url}/api/meeting/update",
                headers=self._headers(),
                json={
                    "active": True,
                    "url": link,
                    "provider": provider_id,
                },
                timeout=10,
            )
            if resp.status_code == 200:
                logger.info("Portal güncel link ile güncellendi.")
                return True
            logger.warning("Portal güncellenemedi (HTTP %s): %s", resp.status_code, resp.text[:150])
        except Exception as exc:
            logger.warning("Portal update_meeting_link hatası: %s", exc)
        return False

    def mark_meeting_ended(self) -> bool:
        """Toplantı kesin sonlandığında portalı bekleme durumuna geçirir."""
        if not self.is_configured():
            return False
        try:
            resp = requests.post(
                f"{self.base_url}/api/meeting/update",
                headers=self._headers(),
                json={
                    "active": False,
                    "url": "",
                },
                timeout=10,
            )
            if resp.status_code == 200:
                logger.info("Portal pasif (toplantı bitti) durumuna alındı.")
                return True
            logger.warning("Portal pasif yapılamadı (HTTP %s)", resp.status_code)
        except Exception as exc:
            logger.warning("Portal mark_meeting_ended hatası: %s", exc)
        return False

    def fetch_whitelist(self) -> Tuple[bool, List[str]]:
        """Oracle portalında kayıtlı aktif kullanıcıların görünen isimlerini çeker."""
        if not self.is_configured():
            return False, []
        try:
            resp = requests.get(
                f"{self.base_url}/api/whitelist",
                headers=self._headers(),
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                names = data.get("names", [])
                if isinstance(names, list):
                    cleaned = [str(n).strip() for n in names if str(n).strip()]
                    return True, cleaned
            logger.warning("Portal whitelist çekilemedi (HTTP %s)", resp.status_code)
        except Exception as exc:
            logger.warning("Portal fetch_whitelist hatası: %s", exc)
        return False, []