import json
import logging
import threading
from typing import Dict, List, Tuple

from core.paths import APP_NAME, get_locales_dir, get_user_locales_dir

logger = logging.getLogger(APP_NAME)


class I18nManager:
    def __init__(self, initial_lang: str = "tr") -> None:
        self._lock = threading.RLock()
        self._locales: Dict[str, Dict[str, str]] = {}
        self._lang = (initial_lang or "tr").strip().lower() or "tr"
        self.reload()

    def reload(self) -> None:
        search_dirs = [
            get_locales_dir(),
            get_user_locales_dir(),
        ]
        loaded: Dict[str, Dict[str, str]] = {}
        for directory in search_dirs:
            if not directory.exists():
                continue
            for file_path in sorted(directory.glob("*.json")):
                lang_code = file_path.stem.strip().lower()
                if not lang_code:
                    continue
                try:
                    with file_path.open("r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        cleaned = {
                            str(k): str(v)
                            for k, v in data.items()
                            if v is not None
                        }
                        loaded.setdefault(lang_code, {}).update(cleaned)
                except Exception as exc:
                    logger.warning("Dil dosyası okunamadı (%s): %s", file_path.name, exc)

        with self._lock:
            self._locales = loaded
            if self._lang not in self._locales and self._locales:
                self._lang = "en" if "en" in self._locales else next(iter(self._locales))

    def set_language(self, lang_code: str) -> None:
        code = (lang_code or "").strip().lower()
        with self._lock:
            if code in self._locales:
                self._lang = code

    @property
    def current_language(self) -> str:
        with self._lock:
            return self._lang

    def available_languages(self) -> List[Tuple[str, str]]:
        """[(kod, görünen_ad), ...] döndürür. Örn: [('en', 'English'), ('tr', 'Türkçe')]"""
        with self._lock:
            items = sorted(self._locales.items())
        result = []
        for code, strings in items:
            display_name = strings.get("_language_name", code.upper())
            result.append((code, display_name))
        return result

    def t(self, key: str, **kwargs) -> str:
        with self._lock:
            text = (
                self._locales.get(self._lang, {}).get(key)
                or self._locales.get("en", {}).get(key)
                or key
            )
        if kwargs:
            try:
                return text.format(**kwargs)
            except Exception as exc:
                logger.debug("Çeviri biçimlendirme hatası (%s): %s", key, exc)
                return text
        return text