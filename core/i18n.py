import json
from pathlib import Path
from typing import Dict, List, Tuple

from core.paths import get_install_dir, get_user_locales_dir


class I18nManager:
    def __init__(self, initial_lang: str = "tr") -> None:
        self._locales: Dict[str, Dict[str, str]] = {}
        self._lang = initial_lang
        self.reload()

    def reload(self) -> None:
        self._locales.clear()
        search_dirs = [
            get_install_dir() / "locales",
            get_user_locales_dir(),
        ]
        for directory in search_dirs:
            if not directory.exists():
                continue
            for file_path in sorted(directory.glob("*.json")):
                lang_code = file_path.stem.lower()
                try:
                    with file_path.open("r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        self._locales.setdefault(lang_code, {}).update(data)
                except Exception:
                    continue

        if self._lang not in self._locales and self._locales:
            self._lang = "en" if "en" in self._locales else next(iter(self._locales))

    def set_language(self, lang_code: str) -> None:
        code = lang_code.lower()
        if code in self._locales:
            self._lang = code

    @property
    def current_language(self) -> str:
        return self._lang

    def available_languages(self) -> List[Tuple[str, str]]:
        """[(kod, görünen_ad), ...] döndürür. Örn: [('en', 'English'), ('tr', 'Türkçe')]"""
        result = []
        for code, strings in sorted(self._locales.items()):
            display_name = strings.get("_language_name", code.upper())
            result.append((code, display_name))
        return result

    def t(self, key: str, **kwargs) -> str:
        text = (
            self._locales.get(self._lang, {}).get(key)
            or self._locales.get("en", {}).get(key)
            or key
        )
        if kwargs:
            try:
                return text.format(**kwargs)
            except Exception:
                return text
        return text