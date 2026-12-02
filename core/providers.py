import copy
import json
import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests

from core.paths import APP_NAME, get_providers_dir, get_user_providers_dir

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
        self._lock = threading.RLock()
        self._sync_lock = threading.Lock()
        self._providers: Dict[str, Dict[str, Any]] = {}
        self.reload()

    def reload(self) -> None:
        """Önce yerleşik, ardından kullanıcı/GitHub dizinindeki platform JSON'larını yükler."""
        bundled_dir = get_providers_dir()
        user_dir = get_user_providers_dir()
        loaded: Dict[str, Dict[str, Any]] = {}

        for is_user_dir, directory in ((False, bundled_dir), (True, user_dir)):
            if not directory.exists():
                continue
            for file_path in sorted(directory.glob("*.json")):
                if file_path.name.lower() == "manifest.json":
                    continue
                try:
                    with file_path.open("r", encoding="utf-8") as f:
                        data = json.load(f)
                    if not isinstance(data, dict):
                        continue
                    pid = str(data.get("id") or "").strip()
                    if not pid:
                        continue
                    data["id"] = pid
                    data["_source_path"] = str(file_path)

                    if is_user_dir and pid in loaded and data.get("custom") is not True:
                        bundled_ver = _parse_ver(loaded[pid].get("version", "0.0.0"))
                        user_ver = _parse_ver(data.get("version", "0.0.0"))
                        if user_ver < bundled_ver:
                            logger.info(
                                "Yerleşik platform daha güncel olduğu için önbellek atlandı (%s: yerleşik v%s > kullanıcı v%s).",
                                pid,
                                loaded[pid].get("version", "0.0.0"),
                                data.get("version", "0.0.0"),
                            )
                            continue

                    loaded[pid] = data
                except Exception as exc:
                    logger.warning("Platform dosyası okunamadı (%s): %s", file_path.name, exc)

        with self._lock:
            self._providers = loaded

    def list_providers(self) -> List[Tuple[str, str]]:
        """[(id, görünen_ad), ...] döndürür."""
        with self._lock:
            snapshot = list(self._providers.items())
        items = []
        for pid, data in sorted(snapshot):
            name = data.get("name", pid)
            ver = data.get("version", "")
            custom_tag = " [Custom]" if data.get("custom") else ""
            label = f"{name} (v{ver}){custom_tag}" if ver else f"{name}{custom_tag}"
            items.append((pid, label))
        return items

    def get(self, provider_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._providers.get(provider_id)
            return copy.deepcopy(data) if data is not None else None

    def sync_from_github(self, manifest_url: str, timeout: int = 8) -> Tuple[bool, int]:
        """
        GitHub'daki manifest.json üzerinden güncel platform tanımlarını indirir.
        Kullanıcının "custom": true olarak işaretlediği dosyalara dokunmaz.
        Dönüş: (basarili_mi, guncellenen_dosya_sayisi)
        """
        if not manifest_url:
            return False, 0

        with self._sync_lock:
            try:
                resp = requests.get(manifest_url, timeout=timeout)
                if resp.status_code != 200:
                    logger.warning("Manifest indirilemedi (HTTP %s)", resp.status_code)
                    return False, 0

                manifest = resp.json()
                entries = manifest.get("providers", []) if isinstance(manifest, dict) else []
                if not isinstance(entries, list):
                    return False, 0

                user_dir = get_user_providers_dir()
                updated_count = 0

                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    pid = str(entry.get("id") or "").strip()
                    raw_file_name = str(entry.get("file") or "").strip()
                    file_name = Path(raw_file_name).name if raw_file_name else ""
                    remote_ver = str(entry.get("version") or "0.0.0").strip()
                    if not pid or not file_name or not file_name.lower().endswith(".json"):
                        continue

                    local_target = user_dir / file_name
                    existing = self.get(pid)

                    # Kullanıcı özel değişiklik yaptıysa üzerine yazma
                    if existing and existing.get("custom") is True:
                        logger.info("Özel platform korundu (senkronize edilmedi): %s", pid)
                        continue

                    local_ver = existing.get("version", "0.0.0") if existing else "0.0.0"
                    if existing and _parse_ver(local_ver) >= _parse_ver(remote_ver):
                        continue

                    file_url = entry.get("url") or urljoin(manifest_url, raw_file_name)
                    tmp_file = local_target.with_suffix(".tmp")
                    try:
                        file_resp = requests.get(file_url, timeout=timeout)
                        if file_resp.status_code != 200:
                            logger.warning(
                                "Platform dosyası indirilemedi (%s, HTTP %s)",
                                pid,
                                file_resp.status_code,
                            )
                            continue

                        parsed = file_resp.json()
                        if not isinstance(parsed, dict) or str(parsed.get("id") or "").strip() != pid:
                            logger.warning("Geçersiz veya id uyumsuz platform JSON'u atlandı: %s", pid)
                            continue

                        with tmp_file.open("w", encoding="utf-8") as f:
                            json.dump(parsed, f, ensure_ascii=False, indent=2)
                        tmp_file.replace(local_target)
                        updated_count += 1
                        logger.info("Platform güncellendi: %s -> v%s", pid, remote_ver)
                    except Exception as entry_exc:
                        tmp_file.unlink(missing_ok=True)
                        logger.warning("Platform indirme/yazma hatası (%s): %s", pid, entry_exc)

                if updated_count > 0:
                    self.reload()
                return True, updated_count
            except Exception as exc:
                logger.warning("GitHub platform senkronizasyon hatası: %s", exc)
                return False, 0