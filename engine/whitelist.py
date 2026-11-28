import re
import unicodedata
from typing import Iterable, Set

_TR_CHAR_MAP = str.maketrans({
    "Ç": "c", "ç": "c",
    "Ğ": "g", "ğ": "g",
    "İ": "i", "I": "i", "ı": "i",
    "Ö": "o", "ö": "o",
    "Ş": "s", "ş": "s",
    "Ü": "u", "ü": "u",
})


def normalize_name(name: str) -> str:
    """Türkçe karakterleri, aksanları ve fazla boşlukları sadeleştirerek karşılaştırmaya hazırlar."""
    if not name:
        return ""
    mapped = name.translate(_TR_CHAR_MAP).lower()
    decomposed = unicodedata.normalize("NFKD", mapped)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s]", " ", ascii_only)
    return re.sub(r"\s+", " ", cleaned).strip()


class WhitelistManager:
    def __init__(self, allowed_names: Iterable[str], extra_system_names: Iterable[str] = ()) -> None:
        self._allowed: Set[str] = set()
        self._notified_unknowns: Set[str] = set()
        self.update_list(allowed_names, extra_system_names)

    def update_list(
        self, allowed_names: Iterable[str], extra_system_names: Iterable[str] = ()
    ) -> None:
        self._allowed.clear()
        for raw in list(allowed_names) + list(extra_system_names):
            norm = normalize_name(raw)
            if norm:
                self._allowed.add(norm)

    def is_allowed(self, display_name: str) -> bool:
        norm = normalize_name(display_name)
        if not norm:
            return False
        if norm in self._allowed:
            return True
        # Örn. "Ahmet Yılmaz (Misafir)" gibi parantez ekli durumlar için başlangıç eşleşmesi
        for allowed in self._allowed:
            if len(allowed) >= 4 and (norm.startswith(allowed + " ") or allowed.startswith(norm + " ")):
                return True
        return False

    def should_notify_unknown(self, display_name: str) -> bool:
        """Aynı izinsiz katılımcı için Telegram'a tekrar tekrar bildirim atılmasını önler."""
        norm = normalize_name(display_name)
        if not norm or norm in self._notified_unknowns:
            return False
        self._notified_unknowns.add(norm)
        return True

    def reset_notifications(self) -> None:
        self._notified_unknowns.clear()