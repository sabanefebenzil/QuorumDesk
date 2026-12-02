from typing import Callable, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    FluentIcon as FIF,
    IconWidget,
    SettingCardGroup,
    StrongBodyLabel,
)

from ui.fluent_cards import ActionButtonCard, FluentScrollPage


class AccountsPage(FluentScrollPage):
    """İlk kurulumda Google ve WhatsApp Web oturumlarını açmak için ayrı Fluent sayfa."""

    openSetupRequested = Signal(list, str)  # (urls, profile_name)

    def __init__(self, translator: Callable[..., str], parent=None) -> None:
        super().__init__(
            object_name="accountsPage",
            title="Hesap Bağlantıları",
            subtitle="İlk otomasyondan önce Google hesabınızı bağlayın; WhatsApp Web kurulumu isteğe bağlıdır.",
            parent=parent,
        )
        self.t = translator
        self._action_cards: List[ActionButtonCard] = []
        self._build_ui()

    def _build_ui(self) -> None:
        # Bilgilendirme Kartı
        info_card = CardWidget(self.view)
        info_lay = QHBoxLayout(info_card)
        info_lay.setContentsMargins(16, 14, 16, 14)
        info_lay.setSpacing(12)

        ic = IconWidget(FIF.INFO, info_card)
        ic.setFixedSize(18, 18)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        t_lbl = StrongBodyLabel("Oturumlar kalıcı profile kaydedilir", info_card)
        b_lbl = BodyLabel(
            "Açılan Chrome penceresinde Google hesabınıza giriş yapın. İsteğe bağlı olarak WhatsApp Web "
            "QR kodunu da okutabilirsiniz (linklere Telegram üzerinden zaten erişilebilir). "
            "İşiniz bitince tarayıcıyı kapatmanız yeterlidir; otomasyon bu oturumları otomatik kullanır.",
            info_card,
        )
        b_lbl.setTextColor(QColor("#606060"), QColor("#a6a6a6"))
        b_lbl.setWordWrap(True)

        text_col.addWidget(t_lbl)
        text_col.addWidget(b_lbl)
        info_lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        info_lay.addLayout(text_col, 1)
        self.vBoxLayout.addWidget(info_card)

        # Ana Hesap Kurulumu (main profili)
        g_main = SettingCardGroup("Ana Otomasyon Profili", self.view)

        both_card = ActionButtonCard(
            FIF.LINK,
            "Google Meet + WhatsApp Web",
            button_text="İkisini Birlikte Aç",
            content="Tek pencerede iki sekme açar; hem Google hem isteğe bağlı WhatsApp girişini tamamlayın.",
            on_click=lambda: self.openSetupRequested.emit(
                ["https://meet.google.com", "https://web.whatsapp.com"], "main"
            ),
            parent=g_main,
        )
        google_card = ActionButtonCard(
            FIF.GLOBE,
            "Google Hesabı (Meet) — Önerilen",
            button_text="Google Girişi Aç",
            content="Toplantıyı başlatacak ana Google hesabına oturum açın (WhatsApp olmadan da çalışır).",
            primary=True,
            on_click=lambda: self.openSetupRequested.emit(
                ["https://accounts.google.com"], "main"
            ),
            parent=g_main,
        )
        wa_card = ActionButtonCard(
            FIF.CHAT,
            "WhatsApp Web (İsteğe Bağlı)",
            button_text="WhatsApp Web Aç",
            content="İsteğe bağlı: Linki WhatsApp grubuna da göndermek isterseniz QR kod ile eşleştirin.",
            on_click=lambda: self.openSetupRequested.emit(
                ["https://web.whatsapp.com"], "main"
            ),
            parent=g_main,
        )

        self._action_cards.extend([both_card, google_card, wa_card])
        g_main.addSettingCards([both_card, google_card, wa_card])
        self.vBoxLayout.addWidget(g_main)

        # İkinci Profil (Yerel Kayıt Botu kullanacaklar için)
        g_rec = SettingCardGroup("Yerel Kayıt Botu Profili (İsteğe Bağlı)", self.view)

        rec_card = ActionButtonCard(
            FIF.VIDEO,
            "Recorder Bot Google Hesabı",
            button_text="Kayıt Profilini Aç",
            content="Yerel Kayıt Botu kullanıyorsanız ikinci Google hesabıyla bu izole profilden giriş yapın.",
            on_click=lambda: self.openSetupRequested.emit(
                ["https://accounts.google.com"], "recorder"
            ),
            parent=g_rec,
        )
        self._action_cards.append(rec_card)
        g_rec.addSettingCard(rec_card)
        self.vBoxLayout.addWidget(g_rec)

    def set_busy(self, busy: bool) -> None:
        for card in self._action_cards:
            card.button.setEnabled(not busy)