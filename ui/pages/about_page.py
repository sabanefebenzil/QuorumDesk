from typing import Callable

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    IconWidget,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    TitleLabel,
    ToolButton,
    ToolTipFilter,
    ToolTipPosition,
)

from core.paths import APP_NAME, APP_VERSION
from ui.fluent_cards import FluentScrollPage

DEV_NAME = "Şaban Efe Benzil"
DEV_WEBSITE_DISPLAY = "sabanefebenzil.github.io"
DEV_WEBSITE_URL = "https://sabanefebenzil.github.io"
DEV_EMAIL = "benzilsabanefe@gmail.com"


class AboutPage(FluentScrollPage):
    """Windows 11 Fluent Hakkında, Geliştirici ve Lisans sayfası."""

    copyEmailRequested = Signal(str)

    def __init__(self, translator: Callable[..., str], parent=None) -> None:
        super().__init__(
            object_name="aboutPage",
            title=translator("nav_about"),
            parent=parent,
        )
        self.t = translator
        self._build_ui()

    def _build_ui(self) -> None:
        # 1. Uygulama & Geliştirici Hero Kartı
        hero = CardWidget(self.view)
        hero_lay = QVBoxLayout(hero)
        hero_lay.setContentsMargins(24, 20, 24, 20)
        hero_lay.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        app_title = TitleLabel(APP_NAME, hero)
        ver_badge = CaptionLabel(f"v{APP_VERSION}  •  GPL-3.0", hero)
        ver_badge.setTextColor(QColor("#606060"), QColor("#a6a6a6"))

        title_row.addWidget(app_title)
        title_row.addWidget(ver_badge, 0, Qt.AlignmentFlag.AlignBottom)
        title_row.addStretch(1)
        hero_lay.addLayout(title_row)

        sub_lbl = BodyLabel(self.t("app_subtitle"), hero)
        sub_lbl.setTextColor(QColor("#606060"), QColor("#a6a6a6"))
        hero_lay.addWidget(sub_lbl)

        hero_lay.addSpacing(12)

        dev_section = CaptionLabel(self.t("about_dev_section"), hero)
        dev_section.setTextColor(QColor("#606060"), QColor("#a6a6a6"))
        hero_lay.addWidget(dev_section)

        dev_name_lbl = SubtitleLabel(DEV_NAME, hero)
        hero_lay.addWidget(dev_name_lbl)

        hero_lay.addSpacing(8)

        # Tıklanabilir Web Sitesi & E-posta Düğmeleri
        actions_row = QHBoxLayout()
        actions_row.setSpacing(8)

        web_btn = PrimaryPushButton(FIF.GLOBE, DEV_WEBSITE_DISPLAY, hero)
        web_btn.setFixedHeight(34)
        web_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(DEV_WEBSITE_URL)))

        mail_btn = PushButton(FIF.MAIL, DEV_EMAIL, hero)
        mail_btn.setFixedHeight(34)
        mail_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(f"mailto:{DEV_EMAIL}")))

        copy_btn = ToolButton(FIF.COPY, hero)
        copy_btn.setFixedSize(34, 34)
        copy_btn.setToolTip(self.t("btn_copy"))
        copy_btn.installEventFilter(ToolTipFilter(copy_btn, 300, ToolTipPosition.TOP))
        copy_btn.clicked.connect(lambda: self.copyEmailRequested.emit(DEV_EMAIL))

        actions_row.addWidget(web_btn)
        actions_row.addWidget(mail_btn)
        actions_row.addWidget(copy_btn)
        actions_row.addStretch(1)
        hero_lay.addLayout(actions_row)

        self.vBoxLayout.addWidget(hero)

        # 2. Lisans & Yasal Bilgilendirme Bölümü (Doğrudan QVBoxLayout içinde)
        legal_heading = SubtitleLabel(self.t("about_legal_section"), self.view)
        self.vBoxLayout.addSpacing(4)
        self.vBoxLayout.addWidget(legal_heading)

        legal_card = CardWidget(self.view)
        legal_lay = QVBoxLayout(legal_card)
        legal_lay.setContentsMargins(20, 16, 20, 16)
        legal_lay.setSpacing(12)

        for icon, key in (
            (FIF.DOCUMENT, "about_license"),
            (FIF.INFO, "about_trademark"),
            (FIF.CERTIFICATE, "about_signing"),
        ):
            row = QHBoxLayout()
            row.setSpacing(12)

            ic = IconWidget(icon, legal_card)
            ic.setFixedSize(16, 16)

            lbl = BodyLabel(self.t(key), legal_card)
            lbl.setWordWrap(True)

            row.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(lbl, 1)
            legal_lay.addLayout(row)

        self.vBoxLayout.addWidget(legal_card)

        # 3. Dayanışma Kartı (Free Palestine)
        solidarity_card = CardWidget(self.view)
        sol_lay = QHBoxLayout(solidarity_card)
        sol_lay.setContentsMargins(20, 14, 20, 14)
        sol_lay.setSpacing(10)

        heart_icon = IconWidget(FIF.HEART, solidarity_card)
        heart_icon.setFixedSize(16, 16)

        palestine_lbl = StrongBodyLabel("Free Palestine", solidarity_card)
        palestine_lbl.setTextColor(QColor("#107c10"), QColor("#6ccb5f"))

        sol_lay.addWidget(heart_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        sol_lay.addWidget(palestine_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        sol_lay.addStretch(1)

        self.vBoxLayout.addWidget(solidarity_card)