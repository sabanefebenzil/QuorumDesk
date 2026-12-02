from typing import Any, Callable, Dict

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QWidget

from qfluentwidgets import (
    CardWidget,
    FluentIcon as FIF,
    PrimaryPushButton,
    PushButton,
    SettingCardGroup,
)

from ui.fluent_cards import FluentScrollPage, LineEditCard, SwitchCard


class IntegrationsPage(FluentScrollPage):
    """WhatsApp Web, Telegram Bot ve Sabit Link Portalı (VPS) sayfası."""

    saveRequested = Signal()
    testTelegramRequested = Signal(str, str)     # (bot_token, chat_id)
    testPortalRequested = Signal(str, str)       # (api_url, api_token)
    pullWhitelistRequested = Signal(str, str)    # (api_url, api_token)

    def __init__(self, translator: Callable[..., str], parent=None) -> None:
        super().__init__(
            object_name="integrationsPage",
            title=translator("nav_integrations"),
            parent=parent,
        )
        self.t = translator
        self._build_groups()

    def _build_groups(self) -> None:
        # 1. WhatsApp Web
        g_wa = SettingCardGroup(self.t("section_whatsapp"), self.view)

        self.waEnabledCard = SwitchCard(FIF.CHAT, self.t("lbl_wa_enabled"), parent=g_wa)
        self.waEnabledCard.checkedChanged.connect(self._sync_wa_fields_enabled)
        self.waGroupCard = LineEditCard(
            FIF.PEOPLE,
            self.t("lbl_wa_group"),
            width=280,
            parent=g_wa,
        )
        self.waTemplateCard = LineEditCard(
            FIF.MESSAGE,
            self.t("lbl_wa_template"),
            width=320,
            parent=g_wa,
        )
        self.waKeepOpenCard = SwitchCard(
            FIF.APPLICATION, self.t("lbl_wa_keep_open"), parent=g_wa
        )

        g_wa.addSettingCards(
            [self.waEnabledCard, self.waGroupCard, self.waTemplateCard, self.waKeepOpenCard]
        )
        self.vBoxLayout.addWidget(g_wa)

        # 2. Telegram Bot API
        g_tg = SettingCardGroup(self.t("section_telegram"), self.view)

        self.tgEnabledCard = SwitchCard(FIF.SEND, self.t("lbl_tg_enabled"), parent=g_tg)
        self.tgTokenCard = LineEditCard(
            FIF.VPN,
            self.t("lbl_tg_token"),
            is_password=True,
            width=280,
            parent=g_tg,
        )
        self.tgChatIdCard = LineEditCard(
            FIF.TAG,
            self.t("lbl_tg_chat_id"),
            width=220,
            parent=g_tg,
        )
        self.tgScreenshotsCard = SwitchCard(
            FIF.PHOTO, self.t("lbl_tg_screenshots"), parent=g_tg
        )

        tg_actions_card = CardWidget(g_tg)
        tg_actions_card.setFixedHeight(60)
        tg_actions_lay = QHBoxLayout(tg_actions_card)
        tg_actions_lay.setContentsMargins(16, 0, 16, 0)
        tg_actions_lay.setSpacing(10)

        self.testTgBtn = PushButton(FIF.SEND, self.t("btn_test_telegram"), tg_actions_card)
        self.testTgBtn.setFixedHeight(34)
        self.testTgBtn.clicked.connect(self._emit_test_telegram)
        tg_actions_lay.addWidget(self.testTgBtn, 0, Qt.AlignmentFlag.AlignVCenter)
        tg_actions_lay.addStretch(1)

        g_tg.addSettingCards(
            [
                self.tgEnabledCard,
                self.tgTokenCard,
                self.tgChatIdCard,
                self.tgScreenshotsCard,
                tg_actions_card,
            ]
        )
        self.vBoxLayout.addWidget(g_tg)

        # 3. Sabit Link Portalı (Self-Hosted VPS)
        g_portal = SettingCardGroup(self.t("section_portal"), self.view)

        self.portalEnabledCard = SwitchCard(
            FIF.GLOBE, self.t("lbl_portal_enabled"), parent=g_portal
        )
        self.portalUrlCard = LineEditCard(
            FIF.LINK,
            self.t("lbl_portal_url"),
            placeholder="https://toplanti.domain.com",
            width=300,
            parent=g_portal,
        )
        self.portalTokenCard = LineEditCard(
            FIF.VPN,
            self.t("lbl_portal_token"),
            is_password=True,
            width=280,
            parent=g_portal,
        )
        self.portalSyncWlCard = SwitchCard(
            FIF.SYNC, self.t("lbl_portal_sync_wl"), parent=g_portal
        )

        portal_actions_card = CardWidget(g_portal)
        portal_actions_card.setFixedHeight(60)
        portal_actions_lay = QHBoxLayout(portal_actions_card)
        portal_actions_lay.setContentsMargins(16, 0, 16, 0)
        portal_actions_lay.setSpacing(10)

        self.testPortalBtn = PushButton(
            FIF.WIFI, self.t("btn_test_portal"), portal_actions_card
        )
        self.testPortalBtn.setFixedHeight(34)
        self.testPortalBtn.clicked.connect(self._emit_test_portal)

        self.pullWlBtn = PushButton(
            FIF.DOWNLOAD, self.t("btn_sync_whitelist"), portal_actions_card
        )
        self.pullWlBtn.setFixedHeight(34)
        self.pullWlBtn.clicked.connect(self._emit_pull_whitelist)

        portal_actions_lay.addWidget(self.testPortalBtn, 0, Qt.AlignmentFlag.AlignVCenter)
        portal_actions_lay.addWidget(self.pullWlBtn, 0, Qt.AlignmentFlag.AlignVCenter)
        portal_actions_lay.addStretch(1)

        g_portal.addSettingCards(
            [
                self.portalEnabledCard,
                self.portalUrlCard,
                self.portalTokenCard,
                self.portalSyncWlCard,
                portal_actions_card,
            ]
        )
        self.vBoxLayout.addWidget(g_portal)

        # Alt Kaydet Çubuğu
        save_bar = QWidget(self.view)
        save_layout = QHBoxLayout(save_bar)
        save_layout.setContentsMargins(0, 8, 0, 8)
        save_layout.addStretch(1)

        self.saveBtn = PrimaryPushButton(FIF.SAVE, self.t("btn_save"), save_bar)
        self.saveBtn.setMinimumWidth(168)
        self.saveBtn.setFixedHeight(36)
        self.saveBtn.clicked.connect(self.saveRequested.emit)
        save_layout.addWidget(self.saveBtn)

        self.vBoxLayout.addWidget(save_bar)

    def _emit_test_telegram(self) -> None:
        self.testTelegramRequested.emit(
            self.tgTokenCard.text().strip(),
            self.tgChatIdCard.text().strip(),
        )

    def _emit_test_portal(self) -> None:
        self.testPortalRequested.emit(
            self.portalUrlCard.text().strip(),
            self.portalTokenCard.text().strip(),
        )

    def _emit_pull_whitelist(self) -> None:
        self.pullWhitelistRequested.emit(
            self.portalUrlCard.text().strip(),
            self.portalTokenCard.text().strip(),
        )

    def _sync_wa_fields_enabled(self, enabled: bool) -> None:
        self.waGroupCard.setEnabled(enabled)
        self.waTemplateCard.setEnabled(enabled)
        self.waKeepOpenCard.setEnabled(enabled)

    # ------------------------------------------------------------------
    # ConfigManager Veri Bağlama
    # ------------------------------------------------------------------
    def load_config(self, data: Dict[str, Any]) -> None:
        wa_enabled = bool(data.get("whatsapp_enabled", False))
        self.waEnabledCard.setChecked(wa_enabled)
        self.waGroupCard.setText(str(data.get("whatsapp_group_name", "")))
        self.waTemplateCard.setText(str(data.get("whatsapp_message_template", "")))
        self.waKeepOpenCard.setChecked(bool(data.get("whatsapp_keep_open_for_commands", True)))
        self._sync_wa_fields_enabled(wa_enabled)

        self.tgEnabledCard.setChecked(bool(data.get("telegram_enabled", False)))
        self.tgTokenCard.setText(str(data.get("telegram_bot_token", "")))
        self.tgChatIdCard.setText(str(data.get("telegram_chat_id", "")))
        self.tgScreenshotsCard.setChecked(
            bool(data.get("telegram_send_error_screenshots", True))
        )

        self.portalEnabledCard.setChecked(bool(data.get("portal_enabled", False)))
        self.portalUrlCard.setText(str(data.get("portal_api_url", "")))
        self.portalTokenCard.setText(str(data.get("portal_api_token", "")))
        self.portalSyncWlCard.setChecked(bool(data.get("portal_sync_whitelist", False)))

    def collect_config(self) -> Dict[str, Any]:
        return {
            "whatsapp_enabled": self.waEnabledCard.isChecked(),
            "whatsapp_group_name": self.waGroupCard.text().strip(),
            "whatsapp_message_template": self.waTemplateCard.text(),
            "whatsapp_keep_open_for_commands": self.waKeepOpenCard.isChecked(),
            "telegram_enabled": self.tgEnabledCard.isChecked(),
            "telegram_bot_token": self.tgTokenCard.text().strip(),
            "telegram_chat_id": self.tgChatIdCard.text().strip(),
            "telegram_send_error_screenshots": self.tgScreenshotsCard.isChecked(),
            "portal_enabled": self.portalEnabledCard.isChecked(),
            "portal_api_url": self.portalUrlCard.text().strip(),
            "portal_api_token": self.portalTokenCard.text().strip(),
            "portal_sync_whitelist": self.portalSyncWlCard.isChecked(),
        }