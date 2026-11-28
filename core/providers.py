import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests

from core.paths import APP_NAME, get_install_dir, get_user_providers_dir

logger = logging.getLogger(APP_NAME)


def _parse_ver(v: str) -> Tuple[int, ...]:
    parts = []
    for p in str(v).strip().lstrip("vV").split("."):
        try:
            parts.append(int("".join(c for c in p if c.isdigit()) or "0"))
        except ValueError:
            parts.append(0)
    return tuple(parts)


class ProviderManager:
    def __init__(self) -> None:
        self._providers: Dict[str, Dict[str, Any]] = {}
        self.reload()

    def reload(self) -> None:
        """Önce yerleşik, ardından kullanıcı/GitHub dizinindeki platform JSON'larını yükler."""
        self._providers.clear()
        search_dirs = [
            get_install_dir() / "providers",
            get_user_providers_dir(),
        ]
        for directory in search_dirs:
            if not directory.exists():
                continue
            for file_path in sorted(directory.glob("*.json")):
                if file_path.name.lower() == "manifest.json":
                    continue
                try:
                    with file_path.open("r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict) and data.get("id"):
                        data["_source_path"] = str(file_path)
                        self._providers[data["id"]] = data
                except Exception as exc:
                    logger.warning("Platform dosyası okunamadı (%s): %s", file_path.name, exc)

    def list_providers(self) -> List[Tuple[str, str]]:
        """[(id, görünen_ad), ...] döndürür."""
        items = []
        for pid, data in sorted(self._providers.items()):
            name = data.get("name", pid)
            ver = data.get("version", "")
            custom_tag = " [Custom]" if data.get("custom") else ""
            label = f"{name} (v{ver}){custom_tag}" if ver else f"{name}{custom_tag}"
            items.append((pid, label))
        return items

    def get(self, provider_id: str) -> Optional[Dict[str, Any]]:
        return self._providers.get(provider_id)

    def sync_from_github(self, manifest_url: str, timeout: int = 8) -> Tuple[bool, int]:
        """
        GitHub'daki manifest.json üzerinden güncel platform tanımlarını indirir.
        Kullanıcının "custom": true olarak işaretlediği dosyalara dokunmaz.
        Dönüş: (basarili_mi, guncellenen_dosya_sayisi)
        """
        if not manifest_url:
            return False, 0

        try:
            resp = requests.get(manifest_url, timeout=timeout)
            if resp.status_code != 200:
                logger.warning("Manifest indirilemedi (HTTP %s)", resp.status_code)
                return False, 0

            manifest = resp.json()
            entries = manifest.get("providers", [])
            if not isinstance(entries, list):
                return False, 0

            user_dir = get_user_providers_dir()
            updated_count = 0

            for entry in entries:
                pid = entry.get("id")
                file_name = entry.get("file")
                remote_ver = entry.get("version", "0.0.0")
                if not pid or not file_name:
                    continue

                local_target = user_dir / file_name
                existing = self._providers.get(pid)

                # Kullanıcı özel değişiklik yaptıysa üzerine yazma
                if existing and existing.get("custom") is True:
                    logger.info("Özel platform korundu (senkronize edilmedi): %s", pid)
                    continue

                local_ver = existing.get("version", "0.0.0") if existing else "0.0.0"
                if existing and _parse_ver(local_ver) >= _parse_ver(remote_ver):
                    continue

                file_url = entry.get("url") or urljoin(manifest_url, file_name)
                file_resp = requests.get(file_url, timeout=timeout)
                if file_resp.status_code != 200:
                    continue

                # Geçerli JSON doğrulaması
                parsed = file_resp.json()
                if not isinstance(parsed, dict) or not parsed.get("id"):
                    continue

                tmp_file = local_target.with_suffix(".tmp")
                with tmp_file.open("w", encoding="utf-8") as f:
                    json.dump(parsed, f, ensure_ascii=False, indent=2)
                tmp_file.replace(local_target)
                updated_count += 1
                logger.info("Platform güncellendi: %s -> v%s", pid, remote_ver)

            self.reload()
            return True, updated_count
        except Exception as exc:
            logger.warning("GitHub platform senkronizasyon hatası: %s", exc)
            return False, 0