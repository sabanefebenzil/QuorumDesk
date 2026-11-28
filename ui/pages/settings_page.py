from typing import Any, Callable, Dict, List, Tuple

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QWidget

from qfluentwidgets import (
    FluentIcon as FIF,
    PrimaryPushButton,
    SettingCardGroup,
)

from ui.fluent_cards import (
    ActionButtonCard,
    ComboCard,
    FluentScrollPage,
    SpinCard,
    SwitchCard,
)


class SettingsPage(FluentScrollPage):
    """Windows 11 Ayarlar tarzında Sistem, Görünüm, Dil ve Güncelleme sayfası."""

    saveRequested = Signal()
    syncProvidersRequested = Signal()
    openDataDirRequested = Signal()
    themeChanged = Signal(str)  # "dark" | "light" | "system"

    def __init__(
        self,
        translator: Callable[..., str],
        available_languages: List[Tuple[str, str]],
        parent=None,
    ) -> None:
        super().__init__(
            object_name="settingsPage",
            title=translator("nav_settings"),
            parent=parent,
        )
        self.t = translator

        self._lang_map = {label: code for code, label in available_languages} or {
            "Türkçe": "tr"
        }
        self._lang_rev = {code: label for label, code in self._lang_map.items()}

        self._theme_map = {
            self.t("theme_dark"): "dark",
            self.t("theme_light"): "light",
            self.t("theme_system"): "system",
        }
        self._theme_rev = {v: k for k, v in self._theme_map.items()}

        self._build_groups()

    def _build_groups(self) -> None:
        # 1. Görünüm & Dil
        g_ui = SettingCardGroup(f"{self.t('lbl_theme')} & {self.t('lbl_language')}", self.view)

        self.languageCard = ComboCard(
            FIF.LANGUAGE,
            self.t("lbl_language"),
            texts=list(self._lang_map.keys()),
            width=220,
            parent=g_ui,
        )
        self.themeCard = ComboCard(
            FIF.BRUSH,
            self.t("lbl_theme"),
            texts=list(self._theme_map.keys()),
            width=220,
            parent=g_ui,
        )
        self.themeCard.currentTextChanged.connect(self._on_theme_selected)

        g_ui.addSettingCards([self.languageCard, self.themeCard])
        self.vBoxLayout.addWidget(g_ui)

        # 2. Başlangıç & Güncelleme
        g_sys = SettingCardGroup(self.t("nav_settings"), self.view)

        self.startupCard = SwitchCard(
            FIF.POWER_BUTTON,
            self.t("lbl_startup"),
            parent=g_sys,
        )
        self.countdownCard = SpinCard(
            FIF.HISTORY,
            self.t("lbl_countdown"),
            minimum=0,
            maximum=600,
            step=5,
            parent=g_sys,
        )
        self.autoSyncCard = SwitchCard(
            FIF.SYNC,
            self.t("lbl_auto_sync"),
            parent=g_sys,
        )
        self.checkUpdatesCard = SwitchCard(
            FIF.UPDATE,
            self.t("lbl_check_updates"),
            parent=g_sys,
        )

        g_sys.addSettingCards(
            [
                self.startupCard,
                self.countdownCard,
                self.autoSyncCard,
                self.checkUpdatesCard,
            ]
        )
        self.vBoxLayout.addWidget(g_sys)

        # 3. Veri & Platform Araçları
        g_tools = SettingCardGroup("QuorumDesk", self.view)

        self.syncNowCard = ActionButtonCard(
            FIF.SYNC,
            self.t("btn_sync_providers"),
            button_text=self.t("btn_sync_providers"),
            on_click=self.syncProvidersRequested.emit,
            parent=g_tools,
        )
        self.openDirCard = ActionButtonCard(
            FIF.FOLDER,
            self.t("btn_open_data_dir"),
            button_text=self.t("btn_open_data_dir"),
            on_click=self.openDataDirRequested.emit,
            parent=g_tools,
        )

        g_tools.addSettingCards([self.syncNowCard, self.openDirCard])
        self.vBoxLayout.addWidget(g_tools)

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

    def _on_theme_selected(self, label: str) -> None:
        theme_code = self._theme_map.get(label, "system")
        self.themeChanged.emit(theme_code)

    # ------------------------------------------------------------------
    # ConfigManager Veri Bağlama
    # ------------------------------------------------------------------
    def load_config(self, data: Dict[str, Any]) -> None:
        lang = data.get("language", "tr")
        default_lang = next(iter(self._lang_map.keys()), "Türkçe")
        self.languageCard.setCurrentText(self._lang_rev.get(lang, default_lang))

        theme = data.get("theme", "dark")
        self.themeCard.setCurrentText(self._theme_rev.get(theme, self.t("theme_dark")))

        self.startupCard.setChecked(bool(data.get("run_on_windows_startup", False)))
        self.countdownCard.setValue(int(data.get("auto_start_countdown_sec", 0)))
        self.autoSyncCard.setChecked(bool(data.get("auto_sync_providers", True)))
        self.checkUpdatesCard.setChecked(bool(data.get("check_updates_on_start", True)))

    def collect_config(self) -> Dict[str, Any]:
        return {
            "language": self._lang_map.get(self.languageCard.currentText(), "tr"),
            "theme": self._theme_map.get(self.themeCard.currentText(), "dark"),
            "run_on_windows_startup": self.startupCard.isChecked(),
            "auto_start_countdown_sec": int(self.countdownCard.value()),
            "auto_sync_providers": self.autoSyncCard.isChecked(),
            "check_updates_on_start": self.checkUpdatesCard.isChecked(),
        }